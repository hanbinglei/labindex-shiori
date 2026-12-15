"""
LabIndex Shiori — Overlay 人工纠错管理器

职责:
  - 写入 overlay_corrections(字段级修正)
  - 写入 overlay_exclusions(排除文件)
  - 写入 overlay_relations(关联关系)
  - 展示当前 overlay 状态
  - 修改后标记文件待重新索引

只读保障: 所有操作仅写本地 SQLite,不碰 NAS
"""

from __future__ import annotations

import json
import logging
import sqlite3
import sys
from contextlib import closing
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from src.config import AppConfig
from src.database.schema import PENDING_INDEX_DDL, VISIBLE_DOCUMENT_IDS, migrate_overlay_direction, normalize_year
from src.relation.direction import overlay_view

logger = logging.getLogger(__name__)

# 允许人工修正的字段
ALLOWED_FIELDS = {"title", "keywords", "year", "subtopic", "researcher"}

# 允许的关联类型
ALLOWED_RELATION_TYPES = {"related", "cites", "cited_by"}


class OverlayManager:
    """
    Overlay 人工纠错管理器

    用法:
        config = AppConfig.load()
        mgr = OverlayManager(config)

        # 修正标题
        mgr.correct(42, 'title', '新しいタイトル')

        # 排除文件
        mgr.exclude(42, '重複ファイル')

        # 添加关联
        mgr.add_relation(42, 43, 'related')
    """

    def __init__(self, config: AppConfig):
        self.config = config
        self._conn: Optional[sqlite3.Connection] = None

    # ============================================================
    # 公开接口
    # ============================================================

    def correct(self, file_id: int, field: str, value: str) -> Dict:
        """
        修正指定文件的指定字段

        流程:
          1. 验证 file_id 存在
          2. 验证 field 在允许列表中
          3. 获取原始值（记录用）
          4. UPSERT 到 overlay_corrections
          5. 在同一事务登记待同步的索引 ID

        Args:
            file_id: auto_files.id
            field: 字段名 (title/keywords/year/subtopic)
            value: 修正后的值
                   keywords 传 JSON 字符串数组,如 '["kw1","kw2"]'

        Returns:
            {"status": "ok", "field": field, "file_id": file_id, ...}
        """
        with closing(self._open_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")

            # 验证 file_id
            file_row = conn.execute(
                "SELECT id, filename, path FROM auto_files WHERE id=? AND status='active'",
                (file_id,),
            ).fetchone()
            if not file_row:
                return {"status": "error", "message": f"文件 ID {file_id} 不存在或非 active 状态"}

            # 验证 field
            if field not in ALLOWED_FIELDS:
                return {
                    "status": "error",
                    "message": f"不支持的字段: {field}。允许: {', '.join(sorted(ALLOWED_FIELDS))}",
                }

            # keywords 需要 JSON 验证
            if field == "keywords":
                try:
                    parsed = json.loads(value)
                    if not isinstance(parsed, list) or not all(isinstance(k, str) for k in parsed):
                        raise ValueError
                    value = json.dumps(parsed, ensure_ascii=False)
                except (json.JSONDecodeError, ValueError):
                    return {"status": "error", "message": "keywords 必须是 JSON 字符串数组，如 '[\"kw1\",\"kw2\"]'"}

            # year 需要整数验证
            if field == "year":
                year = normalize_year(value)
                if year is None:
                    return {"status": "error", "message": f"文档年份须为 1 至 9999 的整数，收到: {value}"}
                value = str(year)

            # 字段来自白名单。重复提交不创建覆盖记录，也不触发重算。
            original = conn.execute(
                "SELECT title, keywords, year, subtopic, researcher FROM auto_metadata WHERE file_id=?",
                (file_id,),
            ).fetchone()
            if not original:
                return {"status": "error", "message": "文件尚未解析"}
            original_value = original[field]
            previous = conn.execute(
                "SELECT corrected_value FROM overlay_corrections WHERE file_id=? AND field_name=?",
                (file_id, field),
            ).fetchone()
            current = previous[0] if previous else original_value
            same = str(current or "").strip() == value.strip()
            if field == "keywords":
                try:
                    same = json.loads(current or "[]") == parsed
                except (ValueError, TypeError):
                    pass
            if same:
                return {"status": "ok", "file_id": file_id, "field": field, "unchanged": True}

            now = datetime.now().isoformat()

            # UPSERT
            conn.execute(
                """
                INSERT INTO overlay_corrections
                    (file_id, field_name, corrected_value, original_value, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(file_id, field_name) DO UPDATE SET
                    corrected_value=excluded.corrected_value,
                    original_value=excluded.original_value,
                    updated_at=excluded.updated_at
                """,
                (file_id, field, value, original_value, now, now),
            )

            # 标记需要重新索引
            self._refresh(conn, file_id, field)

            return {
                "status": "ok",
                "file_id": file_id,
                "field": field,
                "value": value,
                "original": original_value,
                "updated_at": now,
            }

    def _refresh(self, conn, file_id, field=None):
        if field in ("title", "keywords", "subtopic"):
            from src.indexer.classifier import classify_documents
            classify_documents(conn, self.config, file_id)
        self._queue_index_sync(conn, file_id)
        if field != "subtopic":
            # 研究者共享代表文本，排除单篇也会改变其他文档的 IDF。
            from src.relation.engine import RelationEngine
            RelationEngine(self.config, quiet=True).rebuild_in_transaction(conn)

    def restore(self, file_id, field):
        """移除单个覆盖，回到最新自动值，不回填过时的 original_value。"""
        if field not in ALLOWED_FIELDS:
            return {"status": "error", "message": "不支持的字段"}
        with closing(self._open_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            changed = conn.execute(
                "DELETE FROM overlay_corrections WHERE file_id=? AND field_name=? "
                "AND EXISTS (SELECT 1 FROM auto_files WHERE id=? AND status='active')",
                (file_id, field, file_id),
            ).rowcount
            if not changed:
                return {"status": "error", "message": "未找到可恢复的修正"}
            self._refresh(conn, file_id, field)
            return {"status": "ok", "file_id": file_id, "field": field}

    def exclude(self, file_id: int, reason: str = "") -> Dict:
        """
        将文件从检索结果中排除

        Args:
            file_id: auto_files.id
            reason: 排除原因（可选）

        Returns:
            {"status": "ok", "file_id": file_id, ...}
        """
        with closing(self._open_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")

            file_row = conn.execute(
                "SELECT id, filename FROM auto_files WHERE id=? AND status='active'", (file_id,)
            ).fetchone()
            if not file_row:
                return {"status": "error", "message": f"文件 ID {file_id} 不存在"}

            conn.execute(
                "INSERT OR IGNORE INTO overlay_exclusions (file_id, reason) VALUES (?, ?)",
                (file_id, reason),
            )

            self._refresh(conn, file_id)

            return {"status": "ok", "file_id": file_id, "action": "excluded", "reason": reason}

    def include(self, file_id: int) -> Dict:
        """
        将被排除的文件恢复到检索中

        Args:
            file_id: auto_files.id

        Returns:
            {"status": "ok", "file_id": file_id, ...}
        """
        with closing(self._open_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")

            if not conn.execute("SELECT 1 FROM auto_files WHERE id=? AND status='active'", (file_id,)).fetchone():
                return {"status": "error", "message": f"文件 ID {file_id} 不存在"}

            conn.execute(
                "DELETE FROM overlay_exclusions WHERE file_id=?", (file_id,)
            )

            self._refresh(conn, file_id)

            return {"status": "ok", "file_id": file_id, "action": "included"}

    def add_relation(self, file_id_a: int, file_id_b: int,
                     relation_type: str = "related", note: str = "") -> Dict:
        """
        添加文件间关联关系

        Args:
            file_id_a: 第一个文件 ID
            file_id_b: 第二个文件 ID
            relation_type: 关联类型 (related/cites/cited_by)
            note: 备注（可选）

        Returns:
            {"status": "ok", "relation_id": id, ...}
        """
        self._connect()

        if any(type(fid) is not int or not 0 < fid < 2**63 for fid in (file_id_a, file_id_b)):
            self._close()
            return {"status": "error", "message": "关联两端必须是有效的文档 ID"}
        if file_id_a == file_id_b:
            self._close()
            return {"status": "error", "message": "不能关联文档自身"}
        if not isinstance(note, str):
            self._close()
            return {"status": "error", "message": "备注必须是文本"}
        if not isinstance(relation_type, str) or relation_type not in ALLOWED_RELATION_TYPES:
            self._close()
            return {
                "status": "error",
                "message": f"不支持的关联类型: {relation_type}。允许: {', '.join(sorted(ALLOWED_RELATION_TYPES))}",
            }

        # 输入类型相对第一个实参；排序键仅用于唯一约束。
        citing = {"cites": file_id_a, "cited_by": file_id_b}.get(relation_type)
        file_id_a, file_id_b = sorted((file_id_a, file_id_b))
        stored_type = relation_type
        if citing is not None:
            stored_type = "cites" if citing == file_id_a else "cited_by"

        try:
            # CLI 可直接打开尚未迁移的旧库，并发写入时串行检查列。
            self._conn.execute("BEGIN IMMEDIATE")
            endpoints = self._conn.execute(VISIBLE_DOCUMENT_IDS + " AND f.id IN (?, ?)",
                                           (file_id_a, file_id_b)).fetchall()
            if len(endpoints) != 2:
                return {"status": "error", "message": "关联两端都必须是可见文档"}
            migrate_overlay_direction(self._conn)
            cur = self._conn.execute(
                """
                INSERT INTO overlay_relations
                    (file_id_a, file_id_b, relation_type, note, citing_file_id)
                VALUES (?, ?, ?, ?, ?)
                """,
                (file_id_a, file_id_b, stored_type, note, citing),
            )
            relation_id = cur.lastrowid
            self._conn.commit()
            return {"status": "ok", "relation_id": relation_id, "type": relation_type}
        except sqlite3.IntegrityError as exc:
            if exc.sqlite_errorname == "SQLITE_CONSTRAINT_UNIQUE":
                return {"status": "error", "message": "该关联关系已存在"}
            raise
        finally:
            self._close()

    def remove_relation(self, relation_id: int) -> Dict:
        """删除关联关系"""
        self._connect()
        cur = self._conn.execute(
            "DELETE FROM overlay_relations WHERE id=?", (relation_id,)
        )
        affected = cur.rowcount
        self._conn.commit()
        self._close()
        if affected > 0:
            return {"status": "ok", "deleted": True}
        return {"status": "error", "message": f"关联 ID {relation_id} 不存在"}

    def show(self, file_id: int) -> Dict:
        """
        展示指定文件的所有 overlay 状态
        包括: corrections, exclusions, relations
        """
        self._connect()
        conn = self._conn
        conn.row_factory = sqlite3.Row

        # 文件信息
        file_info = conn.execute(
            "SELECT id, filename, path FROM auto_files WHERE id=?",
            (file_id,),
        ).fetchone()

        if not file_info:
            self._close()
            return {"status": "error", "message": f"文件 ID {file_id} 不存在"}

        # overlay_corrections
        corrections = []
        for row in conn.execute(
            "SELECT field_name, corrected_value, original_value, created_at, updated_at "
            "FROM overlay_corrections WHERE file_id=? ORDER BY field_name",
            (file_id,),
        ).fetchall():
            corrections.append({
                "field": row["field_name"],
                "corrected": row["corrected_value"],
                "original": row["original_value"],
                "created": row["created_at"],
                "updated": row["updated_at"],
            })

        # overlay_exclusions
        excluded = conn.execute(
            "SELECT reason, created_at FROM overlay_exclusions WHERE file_id=?",
            (file_id,),
        ).fetchone()

        # overlay_relations
        relations = []
        for row in conn.execute(
            f"""
            SELECT r.*
            FROM overlay_relations r
            WHERE (r.file_id_a=? OR r.file_id_b=?) AND r.file_id_a < r.file_id_b
              AND r.file_id_a IN ({VISIBLE_DOCUMENT_IDS}) AND r.file_id_b IN ({VISIBLE_DOCUMENT_IDS})
            ORDER BY r.id
            """,
            (file_id, file_id),
        ).fetchall():
            view = overlay_view(row, file_id)
            relations.append({
                "id": row["id"],
                "with_file": row["file_id_b"] if row["file_id_a"] == file_id else row["file_id_a"],
                "type": view.pop("relation_type"),
                **view,
                "note": row["note"],
                "created": row["created_at"],
            })

        self._close()

        return {
            "status": "ok",
            "file": {
                "id": file_info["id"],
                "filename": file_info["filename"],
                "path": file_info["path"],
            },
            "corrections": corrections,
            "excluded": bool(excluded),
            "exclude_reason": excluded["reason"] if excluded else None,
            "relations": relations,
        }

    def status(self) -> Dict:
        """展示全局 overlay 统计"""
        self._connect()
        conn = self._conn

        total_corrections = conn.execute(
            "SELECT COUNT(*) FROM overlay_corrections"
        ).fetchone()[0]

        total_exclusions = conn.execute(
            "SELECT COUNT(*) FROM overlay_exclusions"
        ).fetchone()[0]

        total_relations = conn.execute(
            "SELECT COUNT(*) FROM overlay_relations"
        ).fetchone()[0]

        # 按字段统计
        fields = conn.execute(
            "SELECT field_name, COUNT(*) FROM overlay_corrections GROUP BY field_name ORDER BY COUNT(*) DESC"
        ).fetchall()

        self._close()
        return {
            "total_corrections": total_corrections,
            "total_exclusions": total_exclusions,
            "total_relations": total_relations,
            "by_field": {row[0]: row[1] for row in fields},
        }

    # ============================================================
    # 内部
    # ============================================================

    def _open_connection(self):
        conn = sqlite3.connect(self.config.database.path, timeout=2)
        conn.execute("PRAGMA foreign_keys=ON")
        conn.row_factory = sqlite3.Row
        return conn

    def _connect(self):
        self._conn = self._open_connection()

    def _close(self):
        if self._conn:
            self._conn.close()
            self._conn = None

    @staticmethod
    def _queue_index_sync(conn, file_id: int):
        # CLI 也可能直接打开尚未升级的库。
        conn.execute(PENDING_INDEX_DDL)
        conn.execute(
            "INSERT OR IGNORE INTO pending_index_sync(file_id) VALUES (?)",
            (file_id,),
        )
