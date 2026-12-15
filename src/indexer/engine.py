"""
LabIndex Shiori — Meilisearch 索引引擎

职责:
  - 从 SQLite 读取「auto + overlay 合并后」的文档
  - overlay_exclusions 排除的文件不进索引
  - 推入 Meilisearch，配置日语分词和可筛选字段
  - 增量友好：只推变更/新增，已删除的从索引移除
  - fail-safe：Meilisearch 未启动时优雅报错
"""

from __future__ import annotations

import json
import logging
import time
from contextlib import closing
import sqlite3
from uuid import uuid4
from typing import TYPE_CHECKING, Dict, List, Optional

if TYPE_CHECKING:
    import meilisearch

from src.config import AppConfig
from src.database.schema import EFFECTIVE_DOCUMENTS, PENDING_INDEX_DDL, normalize_year
from src.indexer import publication

logger = logging.getLogger(__name__)


def _text_list(raw):
    """容忍旧版混合列表；避免误把对象的键或字符串中的单字当成关键词。"""
    try:
        values = json.loads(raw or "[]")
    except (ValueError, TypeError):
        return ""
    return " ".join(v for v in values if isinstance(v, str)) if isinstance(values, list) else ""


class IndexerEngine:
    """
    索引引擎

    用法:
        config = AppConfig.load()
        engine = IndexerEngine(config)
        engine.index_all()          # 全量重建索引
        engine.index_incremental()  # 增量更新
    """

    def __init__(self, config: AppConfig):
        self.config = config
        self._client: Optional[meilisearch.Client] = None
        self._stats = {
            "pushed": 0,
            "updated": 0,
            "deleted": 0,
            "skipped": 0,
            "errors": 0,
        }
        self._start_time = 0.0

    # ============================================================
    # 公开接口
    # ============================================================

    def index_all(self) -> Dict:
        """
        全量重建索引：
        新索引构建完成后切换到新版本，再清理旧索引。
        """
        self._reset()
        self._print("🔨 全量索引重建开始")
        return self._run_index(recreate=True)

    def index_incremental(self) -> Dict:
        """按当前库和引擎清单的差异更新文档，保留未变化的记录。"""
        self._reset()
        self._print("🔨 增量索引开始")
        return self._run_index(recreate=False)

    # ============================================================
    # 内部
    # ============================================================

    def _reset(self):
        self._stats = {"pushed": 0, "updated": 0, "deleted": 0, "skipped": 0, "errors": 0}
        self._start_time = time.time()

    def _get_client(self, timeout=None) -> meilisearch.Client:
        """获取 Meilisearch 客户端（带连接检查）"""
        if not self.config.meilisearch.enabled:
            raise RuntimeError("相关检索已关闭。")
        import meilisearch
        from meilisearch.errors import MeilisearchCommunicationError
        if self._client is not None:
            return self._client

        ms_config = self.config.meilisearch
        try:
            client = meilisearch.Client(ms_config.url, ms_config.api_key, timeout=timeout)
            # 验证连接
            client.health()
            self._client = client
            return client
        except MeilisearchCommunicationError as e:
            raise ConnectionError(
                f"无法连接到 Meilisearch ({ms_config.url})。\n"
                f"请先运行 Start.bat 启动 Meilisearch 服务，然后重试。"
            ) from e

    def sync_file(self, file_id: int) -> None:
        """修正后按清单补齐差异，首次同步或引擎丢库时也能恢复全部有效资料。"""
        uid = self.config.meilisearch.index_name
        with closing(sqlite3.connect(self.config.database.path, timeout=2)) as conn, conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")
            if not conn.execute("SELECT 1 FROM pending_index_sync WHERE file_id=?", (file_id,)).fetchone():
                return
            client = self._get_client(timeout=3)
            from meilisearch.errors import MeilisearchApiError
            index = client.index(uid)
            try:
                client.get_index(uid)
            except MeilisearchApiError as exc:
                if exc.code != "index_not_found":
                    raise
                self._wait(client, client.create_index(uid, {"primaryKey": "id"}), timeout_ms=10_000)
            actual = publication.manifest(index, publication.library_id(conn))
            if actual and None in actual.values() and not conn.execute(
                    "SELECT 1 FROM library_state WHERE id=1 AND index_uid=?", (uid,)).fetchone():
                raise RuntimeError("旧索引身份未确认，请在核对配置后运行全量索引。")
            documents = self._build_documents(conn)
            expected = publication.stamp(conn, documents)
            if not actual or len(expected) > index.get_pagination_settings().max_total_hits:
                self._configure_index(client, index, len(expected), timeout_ms=10_000)
            self._sync_delta(client, index, documents, expected, actual, timeout_ms=10_000)
            publication.publish(conn, uid, expected, index)
            conn.execute("DELETE FROM pending_index_sync WHERE file_id=?", (file_id,))

    def _run_index(self, recreate: bool):
        """索引主循环"""
        client = self._get_client()
        from meilisearch.errors import MeilisearchApiError
        live_uid = self.config.meilisearch.index_name
        target_uid = live_uid + "_build_" + uuid4().hex if recreate else live_uid
        temporary_created = False
        # 串行化本库的索引写入，防止较早的快照在后一次同步之后发布。
        with closing(sqlite3.connect(self.config.database.path, timeout=60)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")
            try:
                documents = self._build_documents(conn)
                expected = publication.stamp(conn, documents)
                try:
                    client.get_index(live_uid)
                    actual = publication.manifest(client.index(live_uid), publication.library_id(conn))
                except MeilisearchApiError as exc:
                    if exc.code != "index_not_found":
                        raise
                    actual = {}
                    self._wait(client, client.create_index(live_uid, {"primaryKey": "id"}))

                if recreate:
                    self._wait(client, client.create_index(target_uid, {"primaryKey": "id"}))
                    temporary_created = True
                index = client.index(target_uid)
                self._configure_index(client, index, len(documents))
                if recreate:
                    if documents:
                        self._wait(client, index.add_documents(documents, primary_key="id"))
                    self._stats["pushed"] = len(documents)
                    # 临时索引验收成功才切换，切换失败会回滚本次代次记录。
                    publication.publish(conn, live_uid, expected, index)
                    self._wait(client, client.swap_indexes([{"indexes": [live_uid, target_uid]}]))
                else:
                    # 即使本轮为零篇也须清理，包含旧库恢复后遗留的孤立 ID。
                    self._sync_delta(client, index, documents, expected, actual)
                    publication.publish(conn, live_uid, expected, index)
                conn.execute(PENDING_INDEX_DDL)
                conn.execute("DELETE FROM pending_index_sync")
                conn.commit()
            except Exception:
                self._stats["errors"] += 1
                raise
            finally:
                if temporary_created:
                    self._wait(client, client.delete_index(target_uid))
        self._print_summary()
        return self._stats

    def _configure_index(self, client, index, document_count, timeout_ms=300_000):
        settings = {
            # 分页结果应覆盖本次可检索的全部文档，含增量同步后扩大的资料库。
            "pagination": {"maxTotalHits": max(1000, document_count)},
            "searchableAttributes": ["title", "keywords", "abstract", "authors", "researcher", "filename"],
            "filterableAttributes": ["year", "academic_year", "degree", "doc_type", "researcher", "subtopic", "extension"],
            "sortableAttributes": ["year", "academic_year"],
            "localizedAttributes": [{
                "locales": ["jpn", "cmn"],
                "attributePatterns": ["title", "keywords", "abstract"],
            }],
        }
        self._wait(client, index.update_settings(settings), timeout_ms=timeout_ms)

    def _build_documents(self, conn, file_id: Optional[int] = None) -> List[Dict]:
        """
        从 SQLite 构建合并 overlay 后的文档列表

        SQLite 是唯一事实源。此方法实现 overlay 优先合并：
          - title: COALESCE(overlay_corrections.title, auto_metadata.title)
          - 排除 overlay_exclusions 中的文件
        """
        rows = conn.execute(EFFECTIVE_DOCUMENTS + (" AND f.id = ?" if file_id is not None else "") + " ORDER BY f.id",
            (file_id,) if file_id is not None else ()).fetchall()

        documents = []
        # 老库允许使用显示名称人工修正主题。索引统一使用筛选菜单的配置名。
        names = {st.name for topic in self.config.topics for st in topic.subtopics}
        aliases = {}
        for topic in self.config.topics:
            for st in topic.subtopics:
                for lang in ("ja", "zh", "en"):
                    aliases.setdefault(st.display_name(lang), set()).add(st.name)
        labels = {alias: next(iter(values)) for alias, values in aliases.items()
                  if len(values) == 1 and alias not in names}
        for row in rows:
            tags = []
            for value in (row["subtopic"] or "").split(","):
                tag = labels.get(value.strip(), value.strip())
                if tag and tag not in tags:
                    tags.append(tag)
            doc = {
                "id": row["id"],
                "filename": row["filename"],
                "extension": row["extension"],
                "path": row["path"],
                "title": row["title"] or "",
                "title_source": row["title_source"],
                "keywords": row["keywords"] or "[]",
                "keywords_source": row["keywords_source"],
                "year": normalize_year(row["year"]),
                "academic_year": normalize_year(row["academic_year"]),
                "degree": row["degree"] or "",
                "doc_type": row["doc_type"] or "",
                "researcher": row["researcher"] or "",   # M9: 研究者维度
                # subtopic は配列で投入（複数サブテーマのカンマ区切り文字列だと
                # `subtopic = 'x'` フィルタが多主题文書にヒットしないため。配列なら包含判定になる）
                "subtopic": tags,
                "abstract": row["abstract"] or "",
            }

            doc["keywords"] = _text_list(row["keywords"])
            doc["authors"] = _text_list(row["authors"])
            try:
                extra = json.loads(row["extra_metadata"] or "{}")
            except (ValueError, TypeError):
                extra = None
            if not isinstance(extra, dict):
                logger.warning("文件 #%s 附加元数据格式异常，跳过可选字段", row["id"])
            elif isinstance(extra.get("note"), str) and extra["note"]:
                doc["note"] = extra["note"]

            documents.append(doc)

        return documents

    def _sync_delta(self, client, index, documents, expected, actual, timeout_ms=300_000):
        changed = [d for d in documents if actual.get(d["id"]) != expected[d["id"]]]
        stale = list(actual.keys() - expected.keys())
        if changed:
            self._wait(client, index.add_documents(changed, primary_key="id"), timeout_ms=timeout_ms)
        if stale:
            self._wait(client, index.delete_documents(stale), timeout_ms=timeout_ms)
        self._stats.update(pushed=len(changed), deleted=len(stale),
                           updated=sum(d["id"] in actual for d in changed),
                           skipped=len(documents) - len(changed))

    @staticmethod
    def _wait(client, submission, timeout_ms=300_000):
        task = client.wait_for_task(submission.task_uid, timeout_in_ms=timeout_ms, interval_in_ms=100)
        if task.status != "succeeded":
            raise RuntimeError(f"Meilisearch task {submission.task_uid}: {task.status} ({task.error})")

    # ============================================================
    # 输出
    # ============================================================

    def _print(self, msg: str, err: bool = False):
        fp = __import__("sys").stderr if err else __import__("sys").stdout
        print(msg, file=fp, flush=True)

    def _print_summary(self):
        elapsed = time.time() - self._start_time
        s = self._stats
        self._print("")
        self._print("=" * 50)
        self._print("📊 索引完成")
        self._print(f"   推送:   {s['pushed']}")
        self._print(f"   其中更新: {s['updated']}")
        self._print(f"   删除:   {s['deleted']}")
        self._print(f"   错误:   {s['errors']}")
        self._print(f"   耗时:   {elapsed:.1f}s")
        self._print("=" * 50)
