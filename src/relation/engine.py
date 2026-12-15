"""
LabIndex Shiori — 研究关联推算引擎（M10）

六层关联判定规则（编号 = calculate_all 中的执行顺序，确定性优先）：
  1. citation（决定性/确定）：B的论文引用了本研究室A的论文
  2. title_succession（决定性/确定）：标题含明确承接表述（その2等），且找到对应前序
  3. bibliographic_coupling（决定性或候选）：共享参考文献数 ≥ 阈值
  4. keyword（提示性/候选）：关键词重合度超过阈值（最弱，已降级）
  5. title_similarity（提示性/候选）：标题核心词重叠但无承接标识（默认关闭）
  6. intro_similarity（提示性/候选）：序论 TF-IDF 文本相似度（候选主力）

设计原则：
  - 只读：仅读取数据库，不碰文件
  - 规则可配置：阈值和模式写 config.yaml
  - overlay 保障：人工确认/删除的关联，机器不覆盖
"""
from __future__ import annotations

import json
import logging
import math
import re
import sqlite3
from contextlib import closing
import time
from collections import defaultdict, Counter
from functools import lru_cache
from typing import Dict, List, Optional, Set, Tuple

from src.config import AppConfig
from src.database.schema import clear_intro, EFFECTIVE_DOCUMENTS, VISIBLE_DOCUMENT_IDS, normalize_year
from src.relation import citations, upgrade
from src.relation.direction import auto_views, overlay_view
from src.parser.reference_extractor import reference_evidence
from src.parser.text_cleaning import clean_intro_text, is_meaningful_intro

logger = logging.getLogger(__name__)

# 日语/中文停用词（标题相似度计算时过滤）
_STOP_WORDS = {
    "の", "に", "を", "は", "が", "と", "で", "へ", "より",
    "から", "まで", "も", "て", "し", "た", "だ", "です", "ます",
    "について", "による", "に関する", "おける", "ある", "いる",
    "及び", "並びに", "ただ", "ただし", "及びの",
    "于", "的", "之", "和", "与", "在", "对", "就", "被", "由",
    "the", "a", "an", "of", "in", "on", "at", "for", "to",
    "with", "by", "and", "or", "from", "as", "is", "was",
    "are", "were", "be", "been", "being", "have", "has",
    "had", "do", "does", "did", "will", "would", "could",
    "should", "may", "might", "shall", "can",
    # 短字/无意义
    "第", "号", "編", "巻",
}


class RelationEngine:
    """
    关联推算引擎

    用法:
        config = AppConfig.load()
        engine = RelationEngine(config)

        # 执行全量关联推算
        stats = engine.calculate_all()

        # 查询某个文档的所有关联（含 auto + overlay 合并）
        relations = engine.get_relations_for_doc(file_id)
    """

    RELATION_TYPES = {"citation", "title_succession", "keyword", "title_similarity",
                      "intro_similarity", "bibliographic_coupling"}

    def __init__(self, config: AppConfig, *, quiet=False):
        self._quiet = quiet
        self.config = config
        self._conn: Optional[sqlite3.Connection] = None
        self._stats = {
            "citation": 0,
            "title_succession": 0,
            "keyword": 0,
            "title_similarity": 0,
            "intro_similarity": 0,
            "bibliographic_coupling": 0,
        }
        self._start_time = 0.0

        # 预编译承接标识正则
        rc = config.relation
        self._succession_res = [re.compile(p) for p in rc.succession_patterns]
        self._predecessor_res = [re.compile(p) for p in rc.predecessor_patterns]

    # ============================================================
    # 公开接口
    # ============================================================

    def calculate_all(self) -> Dict:
        """
        全量关联推算：
        1. 清空 auto_relations 表
        2. 应用六层规则
        3. 人工确认的保留，人工拒绝的不重建
        """
        with closing(sqlite3.connect(self.config.database.path, timeout=60)) as conn, conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")
            return self.rebuild_in_transaction(conn)

    def rebuild_in_transaction(self, conn, *, upgrading=False):
        """与人工修正同事务更新，失败时由调用方一起回滚。"""
        if not conn.in_transaction:
            raise ValueError("需要调用方开启事务")
        if not upgrading:
            upgrade.require_current(conn, self.config)
        conn.execute("UPDATE library_state SET relation_rules=? WHERE id=1", (upgrade.fingerprint(self.config),))
        self._reset()
        self._conn = conn
        try:
            # 清空机器关联（但保留被人工 confirm 的）
            self._clear_recomputable()

            # 获取所有 active 文档的元数据
            docs = self._load_all_docs()

            if len(docs) < 2:
                self._calc_citation()
                self._print("⚠️ 文档数不足 2，无法计算关联")
                return self._stats

            self._print(f"📊 载入 {len(docs)} 篇文档，开始推算...")

            # --- 规则1: 参考文献引用（citation）---
            self._calc_citation()

            # --- 规则2: 标题承接（title_succession）---
            self._calc_title_succession(docs)

            # --- 规则3: 书目耦合（bibliographic_coupling）---
            if self.config.relation.bc_enabled:
                self._calc_bibliographic_coupling(docs)

            # --- 规则4: 关键词重合（keyword）---
            self._calc_keyword_overlap(docs)

            # --- 规则5: 标题相似（title_similarity）---
            if self.config.relation.title_similarity_enabled:
                self._calc_title_similarity(docs)

            # --- 规则6: 序论 TF-IDF 相似（intro_similarity）---
            if self.config.relation.intro_similarity_enabled:
                self._calc_intro_similarity(docs)

            self._print_summary()

            return self._stats
        finally:
            self._conn = None

    def get_relations_for_doc(self, file_id: int) -> List[Dict]:
        """
        查询指定文档的所有关联：六层机器关联（auto_relations，已排除人工 reject）
        + 人工关联（overlay_relations）。附带目标文档的标题/文件名/研究者/年度，
        按可信度排序（确定优先），并过滤掉已删除/被排除的目标。

        Returns:
            list of dict: {
                "target_id", "target_title", "target_filename",
                "target_researcher", "target_year",
                "relation_type", "confidence" ('确定'/'候选'),
                "detail" (dict|str|None), "source" ('auto'|'overlay'),
                "direction" ('cites'/'cited_by'/'unknown'/None，相对 file_id),
                "citing_file_id", "cited_file_id" (int|None；互引返回两项),
            }
        """
        conn = citations.read_snapshot(self.config.database.path, self.config.relation)
        if not conn.execute("""SELECT 1 FROM auto_files f WHERE id=? AND status='active'
                            AND NOT EXISTS (SELECT 1 FROM overlay_exclusions WHERE file_id=f.id)""",
                            (file_id,)).fetchone():
            conn.close()
            return []
        raw: List[Dict] = []

        # 1. auto_relations（双向，排除被 reject 的）
        rows = conn.execute("""
            SELECT CASE WHEN a.source_file_id = ? THEN a.target_file_id ELSE a.source_file_id END AS other_id,
                   a.relation_type, a.confidence, a.detail
            FROM expanded_relations a
            WHERE (a.source_file_id = ? OR a.target_file_id = ?)
              AND NOT EXISTS (
                  SELECT 1 FROM overlay_relation_actions o
                  WHERE o.source_file_id = a.source_file_id
                    AND o.target_file_id = a.target_file_id
                    AND o.relation_type = a.relation_type
                    AND o.action = 'reject')
        """, (file_id, file_id, file_id)).fetchall()
        for r in rows:
            raw.extend({
                "target_id": r["other_id"],
                "relation_type": r["relation_type"],
                "confidence": r["confidence"],
                "source": "auto",
                **view,
            } for view in auto_views(r, file_id))

        # 2. overlay_relations（人工建的，视为确定）
        rows = conn.execute(f"""
            SELECT CASE WHEN file_id_a = ? THEN file_id_b ELSE file_id_a END AS other_id,
                   *
            FROM overlay_relations
            WHERE (file_id_a = ? OR file_id_b = ?) AND file_id_a < file_id_b
              AND file_id_a IN ({VISIBLE_DOCUMENT_IDS}) AND file_id_b IN ({VISIBLE_DOCUMENT_IDS})
        """, (file_id, file_id, file_id)).fetchall()
        for r in rows:
            raw.append({
                "target_id": r["other_id"],
                **overlay_view(r, file_id),
                "confidence": "确定",
                "detail": r["note"],
                "source": "overlay",
            })

        if not raw:
            conn.close()
            return []

        # 3. 批量取目标文档信息（overlay 优先；排除 deleted/excluded）
        target_ids = sorted({x["target_id"] for x in raw})
        citing_entries = [x["detail"] for x in raw if x["relation_type"] == "citation"
                          and isinstance(x["detail"], dict) and "candidates" in x["detail"]
                          and x["detail"].get("reference_file_id") == file_id]
        target_ids = sorted(set(target_ids).union(c["id"] for e in citing_entries for c in e["candidates"]))
        placeholders = ",".join("?" * len(target_ids))
        info: Dict[int, Dict] = {}
        for r in conn.execute(f"""
            SELECT id, filename, title, researcher, academic_year FROM ({EFFECTIVE_DOCUMENTS})
            WHERE id IN ({placeholders})
        """, target_ids).fetchall():
            info[r["id"]] = {
                "title": r["title"], "filename": r["filename"],
                "researcher": r["researcher"], "academic_year": normalize_year(r["academic_year"]),
            }
        rejected = {r[0] for r in conn.execute("""
            SELECT CASE WHEN source_file_id=? THEN target_file_id ELSE source_file_id END
            FROM overlay_relation_actions WHERE relation_type='citation' AND action='reject'
            AND (source_file_id=? OR target_file_id=?)""", (file_id, file_id, file_id))}
        for entry in citing_entries:
            entry["candidates"] = [c for c in entry["candidates"] if c["id"] in info and c["id"] not in rejected]
        conn.close()

        # 4. 组装 + 过滤不可见目标
        results: List[Dict] = []
        for x in raw:
            meta = info.get(x["target_id"])
            if not meta:
                continue  # 目标已删除/被排除
            x["target_title"] = meta["title"]
            x["target_filename"] = meta["filename"]
            x["target_researcher"] = meta["researcher"]
            x["target_year"] = meta["academic_year"]
            results.append(x)

        # 5. 排序：确定优先，再按关联类型（决定性在前）
        _conf_rank = {"确定": 0, "確定": 0, "候选": 1, "候補": 1}
        _type_rank = {"citation": 0, "title_succession": 1, "bibliographic_coupling": 2,
                      "intro_similarity": 3, "keyword": 4, "title_similarity": 5}
        results.sort(key=lambda r: (_conf_rank.get(r["confidence"], 2),
                                    _type_rank.get(r["relation_type"], 9)))
        return results

    def get_all_relations(self, include_overlay: bool = False) -> List[Dict]:
        """返回文件对及证据。direction 相对 source_file_id，互引共用行 ID。"""
        conn = citations.read_snapshot(self.config.database.path, self.config.relation)
        rows = conn.execute(f"""
            SELECT a.id, a.source_file_id, a.target_file_id,
                   a.relation_type, a.confidence, a.detail,
                   sm.filename AS src_filename, tm.filename AS tgt_filename,
                   sm.title AS src_title, tm.title AS tgt_title
            FROM expanded_relations a
            JOIN ({EFFECTIVE_DOCUMENTS}) sm ON sm.id = a.source_file_id
            JOIN ({EFFECTIVE_DOCUMENTS}) tm ON tm.id = a.target_file_id
            WHERE NOT EXISTS (
                SELECT 1 FROM overlay_relation_actions o
                WHERE o.source_file_id = a.source_file_id
                  AND o.target_file_id = a.target_file_id
                  AND o.relation_type = a.relation_type
                  AND o.action = 'reject'
            )
            ORDER BY a.relation_type, a.source_file_id
        """).fetchall()

        results = []
        for r in rows:
            results.extend({
                "id": r["id"],
                "source_file_id": r["source_file_id"],
                "target_file_id": r["target_file_id"],
                "relation_type": r["relation_type"],
                "confidence": r["confidence"],
                "source": "auto",
                **view,
                "source_title": r["src_title"],
                "target_title": r["tgt_title"],
                "source_filename": r["src_filename"],
                "target_filename": r["tgt_filename"],
            } for view in auto_views(r, r["source_file_id"]))
        if include_overlay:
            for r in conn.execute(f"""
                SELECT o.*, sm.filename AS src_filename, tm.filename AS tgt_filename,
                       sm.title AS src_title, tm.title AS tgt_title
                FROM overlay_relations o
                JOIN ({EFFECTIVE_DOCUMENTS}) sm ON sm.id = o.file_id_a
                JOIN ({EFFECTIVE_DOCUMENTS}) tm ON tm.id = o.file_id_b
                WHERE o.file_id_a < o.file_id_b
            """):
                results.append({
                    "id": r["id"], "source": "overlay",
                    "source_file_id": r["file_id_a"], "target_file_id": r["file_id_b"],
                    "source_filename": r["src_filename"], "target_filename": r["tgt_filename"],
                    "source_title": r["src_title"], "target_title": r["tgt_title"],
                    "confidence": "确定", "detail": r["note"],
                    **overlay_view(r, r["file_id_a"]),
                })
        conn.close()
        return results

    def get_researcher_profile(self, name: str) -> Dict:
        """
        汇总一名研究者的「研究经纬」：历年文档 + 师承/后辈/同辈关系。

        - 文档：该研究者名下所有 active 文档（overlay 优先），按 academic_year 分组。
        - 传承：从 auto_relations（六层关联，已排除人工 reject）里，取一端属于此人、
          另一端属于他人的边，映射到研究者级。引用按实际引用方区分，旧引用归入 unknown。
          其他关联保留原有学年度分组。

        只读：仅查询数据库。返回结构对 jsonify 友好（无 set）。
        """
        conn = sqlite3.connect(self.config.database.path)
        conn.row_factory = sqlite3.Row

        # 1) 该研究者名下文档（overlay 优先 researcher/title/year/subtopic）
        my_docs = conn.execute(f"""
            SELECT id, filename, extension, title, academic_year, subtopic, year, degree, doc_type, ref_count
            FROM ({EFFECTIVE_DOCUMENTS}) WHERE researcher = ? ORDER BY academic_year, doc_type
        """, (name,)).fetchall()
        file_to_node = {
            r["id"]: (r["researcher"], normalize_year(r["academic_year"]))
            for r in conn.execute(f"SELECT id, researcher, academic_year FROM ({EFFECTIVE_DOCUMENTS})")
        }
        conn.close()

        # 3) 聚合文档：按学年度分组 + 收集学位/子主题/年份
        my_file_ids = set()
        years_map: Dict[Optional[int], List[Dict]] = {}
        subtopics: Set[str] = set()
        degree = None
        _deg_rank = {"D": 3, "M": 2, "B": 1}
        for d in my_docs:
            my_file_ids.add(d["id"])
            y = normalize_year(d["academic_year"])
            years_map.setdefault(y, []).append({
                "id": d["id"],
                "title": d["title"] or d["filename"],
                "doc_type": d["doc_type"],
                "extension": d["extension"],
                "year": normalize_year(d["year"]),
                "ref_count": d["ref_count"] or 0,
            })
            if d["degree"] and _deg_rank.get(d["degree"], 0) > _deg_rank.get(degree, 0):
                degree = d["degree"]
            if d["subtopic"]:
                for s in str(d["subtopic"]).split(","):
                    s = s.strip()
                    if s:
                        subtopics.add(s)

        documents = [
            {"academic_year": y, "items": items}
            for y, items in sorted(years_map.items(), key=lambda kv: (kv[0] is None, kv[0]))
        ]

        # 4) 传承：遍历六层关联，取跨研究者的边，按年度分上下游
        preds: Dict[Tuple, Dict] = {}
        succs: Dict[Tuple, Dict] = {}
        peers: Dict[Tuple, Dict] = {}
        unknown: Dict[Tuple, Dict] = {}
        for e in self.get_all_relations(include_overlay=True):
            s_fid, t_fid = e["source_file_id"], e["target_file_id"]
            s_in, t_in = s_fid in my_file_ids, t_fid in my_file_ids
            if s_in == t_in:
                continue  # 两端都属于他（自身内部）或都不属于（无关）→ 跳过
            my_fid = s_fid if s_in else t_fid
            other_fid = t_fid if s_in else s_fid
            other_res, other_year = file_to_node.get(other_fid, (None, None))
            if not other_res or other_res == name:
                continue
            my_year = file_to_node.get(my_fid, (None, None))[1]
            bucket = peers
            if e["direction"] == "unknown":
                bucket = unknown
            elif e["citing_file_id"] is not None:
                bucket = preds if e["citing_file_id"] == my_fid else succs
            elif other_year is not None and my_year is not None:
                if other_year < my_year:
                    bucket = preds
                elif other_year > my_year:
                    bucket = succs
            key = (other_res, other_year)
            rec = bucket.get(key)
            if rec is None:
                rec = {"researcher": other_res, "academic_year": other_year, "relations": set()}
                bucket[key] = rec
            kind = e["relation_type"]
            if kind in ("cites", "cited_by"):
                kind = "cites" if e["citing_file_id"] == my_fid else "cited_by"
            detail = e.get("detail")
            status = detail.get("status", "") if kind == "citation" and isinstance(detail, dict) else ""
            rec["relations"].add((kind, e["confidence"], status))

        def _finalize(bucket: Dict[Tuple, Dict]) -> List[Dict]:
            out = []
            for rec in bucket.values():
                out.append({
                    "researcher": rec["researcher"],
                    "academic_year": rec["academic_year"],
                    "relations": [{"type": rt, "confidence": cf, "citation_status": status or None}
                                  for rt, cf, status in sorted(rec["relations"])],
                })
            out.sort(key=lambda r: (r["academic_year"] is None, r["academic_year"], r["researcher"]))
            return out

        return {
            "researcher": name,
            "degree": degree,
            "doc_count": len(my_file_ids),
            "years": sorted([y for y in years_map.keys() if y is not None]),
            "subtopics": sorted(subtopics),
            "documents": documents,
            "lineage": {
                "predecessors": _finalize(preds),
                "successors": _finalize(succs),
                "peers": _finalize(peers),
                "unknown": _finalize(unknown),
            },
        }

    # ============================================================
    # 内部方法
    # ============================================================

    def _reset(self):
        self._stats = {"citation": 0, "title_succession": 0, "keyword": 0,
                       "title_similarity": 0, "intro_similarity": 0,
                       "bibliographic_coupling": 0}
        self._start_time = time.time()

    def _clear_recomputable(self):
        """
        清空可重新计算的机器关联（保留被人工 confirm 的）
        """
        clear_intro(self._conn)
        # 删除未被人工确认的 auto_relations
        self._conn.execute("""
            DELETE FROM auto_relations
            WHERE NOT EXISTS (
                SELECT 1 FROM overlay_relation_actions o
                WHERE o.source_file_id = auto_relations.source_file_id
                  AND o.target_file_id = auto_relations.target_file_id
                  AND o.relation_type = auto_relations.relation_type
                  AND o.action = 'confirm'
            )
        """)
        self._print("  清空旧机器关联（保留人工确认的）")

    def _load_all_docs(self) -> List[Dict]:
        """加载所有 active 文档的元数据"""
        rows = self._conn.execute(f"SELECT * FROM ({EFFECTIVE_DOCUMENTS}) ORDER BY id")

        docs = []
        for r in rows:
            # 解析 keywords JSON
            kw = []
            if r["keywords"]:
                try:
                    kw = json.loads(r["keywords"])
                    if not isinstance(kw, list):
                        kw = []
                except (json.JSONDecodeError, TypeError):
                    kw = []

            # 解析 references JSON
            refs = []
            if r["references_text"]:
                try:
                    refs = json.loads(r["references_text"])
                    if not isinstance(refs, list):
                        refs = []
                except (json.JSONDecodeError, TypeError):
                    refs = []

            # 解析 extra_metadata（内含 intro_text 等）
            extra = {}
            if r["extra_metadata"]:
                try:
                    extra = json.loads(r["extra_metadata"])
                    if not isinstance(extra, dict):
                        extra = {}
                except (json.JSONDecodeError, TypeError):
                    extra = {}

            docs.append({
                "id": r["id"],
                "title": r["title"] or "",
                "filename": r["filename"],
                "keywords": [k.lower() for k in kw if isinstance(k, str)],
                "keywords_raw": kw,
                "authors": r["authors"],
                "year": normalize_year(r["year"]),
                "academic_year": normalize_year(r["academic_year"]),
                "doc_type": r["doc_type"] or "",
                "researcher": r["researcher"],
                "references_text": refs,
                "abstract": r["abstract"] or "",
                "extra_metadata": extra,
            })
        return docs

    # ============================================================
    # 规则1: 参考文献引用（citation）
    # ============================================================

    def _calc_citation(self):
        self._stats["citation"] = citations.rebuild(self._conn, self.config.relation)
        self._print(f"  📖 引用关联: {self._stats['citation']} 条")

    # ============================================================
    # 规则2: 标题承接（title_succession）
    # ============================================================

    def _calc_title_succession(self, docs: List[Dict]):
        """
        规则2: 标题承接标识 → 决定性关联

        对每篇文档：
          1. 检查标题是否含承接标识（その2、第2報、続報等）
          2. 若含有，去掉承接标识，得到"基干标题"
          3. 在同年度或前序年度中找"基干标题" + "前序标识"的文档
        """
        # 按 researcher + academic_year 分组（同一研究者的研究序列）
        by_researcher = defaultdict(list)
        for d in docs:
            by_researcher[d["researcher"] or "__no_researcher__"].append(d)

        counted = 0

        for researcher, group_docs in by_researcher.items():
            for doc in group_docs:
                title = doc["title"]
                if not title:
                    continue

                base_title, successor_type = self._extract_succession_info(title)
                if base_title is None:
                    continue

                # 寻找对应前序
                predecessor_id = self._find_predecessor(
                    doc, base_title, successor_type, group_docs
                )

                if predecessor_id is not None:
                    self._insert_relation(
                        predecessor_id, doc["id"],
                        relation_type="title_succession",
                        confidence="确定",
                        detail={
                            "successor_title": title[:200],
                            "base_title": base_title[:200],
                            "marker": successor_type,
                        },
                    )
                    counted += 1

        self._stats["title_succession"] = counted
        self._print(f"  🔗 标题承接: {counted} 条")

    def _extract_succession_info(self, title: str) -> Tuple[Optional[str], Optional[str]]:
        """
        从标题中提取承接信息和基干标题

        Returns:
            (base_title, successor_type):
                base_title: 去掉承接标识后的基干标题
                successor_type: 匹配到的承接标识（如 'その2'）
            若无承接标识，返回 (None, None)
        """
        for suc_re in self._succession_res:
            m = suc_re.search(title)
            if m:
                # 去掉匹配到的承接标识，得到基干标题
                marker = m.group(1) if m.lastindex else m.group(0)
                base = suc_re.sub("", title).strip()
                # 清理残留的空白/括号
                base = re.sub(r"\s+", " ", base).strip()
                base = base.rstrip("（").rstrip("(").strip()
                if base:
                    return base, marker
        return None, None

    def _find_predecessor(self, current_doc: Dict, base_title: str,
                           successor_type: str, group: List[Dict]) -> Optional[int]:
        """
        寻找前序文档

        策略：
          1. 在同 researcher 组内找
          2. 标题去掉承接标识后，匹配"基干标题 + 前序标识"
          3. 优先年度更早的
        """
        current_year = current_doc.get("academic_year") or current_doc.get("year") or 9999

        candidates = []
        for d in group:
            if d["id"] == current_doc["id"]:
                continue

            d_title = d["title"]
            if not d_title:
                continue

            # 检查这篇是否含前序标识
            for pre_re in self._predecessor_res:
                m = pre_re.search(d_title)
                if m:
                    pre_base = pre_re.sub("", d_title).strip()
                    pre_base = re.sub(r"\s+", " ", pre_base).strip()

                    # 基干标题匹配
                    if self._titles_match(base_title, pre_base):
                        d_year = d.get("academic_year") or d.get("year") or 0
                        if d_year <= current_year:
                            candidates.append((d_year, d["id"]))
                    break

        if candidates:
            # 选最近的前序
            candidates.sort(key=lambda x: -x[0])
            return candidates[0][1]

        return None

    @staticmethod
    def _titles_match(a: str, b: str) -> bool:
        """判断两个基干标题是否匹配（模糊）"""
        a_clean = re.sub(r"\s+", " ", a.strip()).lower()
        b_clean = re.sub(r"\s+", " ", b.strip()).lower()

        if a_clean == b_clean:
            return True

        # 包含匹配
        if len(a_clean) >= 10 and a_clean in b_clean:
            return True
        if len(b_clean) >= 10 and b_clean in a_clean:
            return True

        # 核心词重叠率
        a_words = set(re.findall(r"[\u4e00-\u9fff\u3040-\u309f\u30a0-\u30ff\w]+", a_clean))
        b_words = set(re.findall(r"[\u4e00-\u9fff\u3040-\u309f\u30a0-\u30ff\w]+", b_clean))

        if not a_words or not b_words:
            return False

        intersection = a_words & b_words
        # 核心 Jaccard 相似度
        jaccard = len(intersection) / len(a_words | b_words)
        return jaccard >= 0.5

    # ============================================================
    # 规则3: 书目耦合（bibliographic_coupling）
    # ============================================================

    def _calc_bibliographic_coupling(self, docs: List[Dict]):
        """
        规则3: 书目耦合 → 决定性(≥阈值) 或 候选关联(=1)

        对每对文档，计算其共享参考文献的数量。
        参考文件通过归一化指纹匹配（去前缀序号 + 字符归一化）。
        """
        bc = self.config.relation
        min_shared = bc.bc_min_shared_refs
        certain_th = bc.bc_certain_threshold
        strip_pats = [re.compile(p) for p in bc.bc_strip_prefixes]
        year_pat = re.compile(bc.bc_year_pattern)

        counted = 0
        existing_definitive = self._get_existing_definitive_pairs()

        # 1) 为每篇有参考文献的文档建立指纹集合
        doc_refs = {}  # doc_id → set of fingerprints
        for d in docs:
            refs = d.get("references_text", []) or []
            if not refs:
                continue
            fingerprints = set()
            for raw_ref in refs:
                text = reference_evidence(raw_ref)
                if not text:
                    continue
                # 去掉前缀序号
                for pat in strip_pats:
                    text = pat.sub("", text).strip()
                if not text:
                    continue
                # 提取年份并附在指纹后（辅助区分）
                years = year_pat.findall(text)
                year_suffix = f"@@{years[0]}" if years else ""
                # 生成指纹：去除非中日文字符，取前60字符
                # 保留中日文字母数字，去除标点空格
                clean = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff\u3040-\u309f\u30a0-\u30ff]", "", text)
                if len(clean) < 15:
                    continue  # 太短不可能是有效参考文献
                fingerprint = clean[:60].lower() + year_suffix
                fingerprints.add(fingerprint)
            if fingerprints:
                doc_refs[d["id"]] = fingerprints

        if len(doc_refs) < 2:
            self._stats["bibliographic_coupling"] = 0
            self._print(f"  📚 书目耦合: 0 条（有参考文献的文档不足 2 篇）")
            return

        # 2) 两两比对
        doc_ids = list(doc_refs.keys())
        for i in range(len(doc_ids)):
            for j in range(i + 1, len(doc_ids)):
                id1, id2 = doc_ids[i], doc_ids[j]
                pair = (id1, id2)
                if pair in existing_definitive:
                    continue

                shared = doc_refs[id1] & doc_refs[id2]
                n_shared = len(shared)
                if n_shared < min_shared:
                    continue

                confidence = "确定" if n_shared >= certain_th else "候选"
                self._insert_relation(
                    id1, id2,
                    relation_type="bibliographic_coupling",
                    confidence=confidence,
                    detail={
                        "shared_refs": n_shared,
                        "min_shared": min_shared,
                        "certain_threshold": certain_th,
                        "shared_fingerprints": list(shared)[:5],
                    },
                )
                counted += 1

        self._stats["bibliographic_coupling"] = counted
        self._print(f"  📚 书目耦合: {counted} 条")

    # ============================================================
    # 规则4: 关键词重合（keyword）
    # ============================================================

    def _calc_keyword_overlap(self, docs: List[Dict]):
        """
        规则4: 关键词重合 → 候选关联

        对每对文档（排除已有更强关联的），计算关键词 Jaccard 相似度。
        """
        threshold = self.config.relation.keyword_overlap_threshold
        counted = 0

        # 已有确定关联的 pair 跳过（不重复计算提示性关联）
        existing_definitive = self._get_existing_definitive_pairs()

        for i in range(len(docs)):
            for j in range(i + 1, len(docs)):
                d1, d2 = docs[i], docs[j]

                # 跳过已有确定关联的
                pair = (d1["id"], d2["id"])
                if pair in existing_definitive:
                    continue

                kw1 = set(d1["keywords"])
                kw2 = set(d2["keywords"])

                if not kw1 or not kw2:
                    continue

                intersection = kw1 & kw2
                union = kw1 | kw2

                if not union:
                    continue

                jaccard = len(intersection) / len(union)

                if jaccard >= threshold:
                    self._insert_relation(
                        d1["id"], d2["id"],
                        relation_type="keyword",
                        confidence="候选",
                        detail={
                            "jaccard": round(jaccard, 3),
                            "overlap_keywords": list(intersection)[:10],
                            "threshold": threshold,
                        },
                    )
                    counted += 1

        self._stats["keyword"] = counted
        self._print(f"  🏷️ 关键词关联: {counted} 条")

    # ============================================================
    # 规则5: 标题相似（title_similarity）
    # ============================================================

    def _calc_title_similarity(self, docs: List[Dict]):
        """
        规则5: 标题措辞相似 → 候选关联

        对每对无更强关联的文档，计算标题核心词重叠率。
        """
        threshold = self.config.relation.title_similarity_threshold
        counted = 0

        # 已有任何关联的 pair 跳过
        existing_all = self._get_existing_all_pairs()

        # 每个题名只需解析一次，避免在所有文件对之间重复分词和正则匹配。
        features = {title: (self._extract_succession_info(title)[0], self._extract_core_words(title))
                    for title in {doc["title"] for doc in docs} if title}
        for i in range(len(docs)):
            for j in range(i + 1, len(docs)):
                d1, d2 = docs[i], docs[j]

                pair = (d1["id"], d2["id"])
                if pair in existing_all:
                    continue

                title1 = d1["title"]
                title2 = d2["title"]

                if not title1 or not title2:
                    continue

                # 跳过标题承接的基干标题匹配（那归规则2）
                base1, words1 = features[title1]
                base2, words2 = features[title2]
                if base1 and base2 and self._titles_match(base1, base2):
                    existing_all.add(pair)
                    continue

                if not words1 or not words2:
                    continue

                intersection = words1 & words2
                # 使用 Dice 系数（更适合同长度标题的比较）
                dice = 2 * len(intersection) / (len(words1) + len(words2))

                if dice >= threshold:
                    self._insert_relation(
                        d1["id"], d2["id"],
                        relation_type="title_similarity",
                        confidence="候选",
                        detail={
                            "dice": round(dice, 3),
                            "overlap_words": list(intersection)[:10],
                            "threshold": threshold,
                        },
                    )
                    counted += 1

        self._stats["title_similarity"] = counted
        self._print(f"  📝 标题相似: {counted} 条")

    # ============================================================
    # 规则6: 序论 TF-IDF 相似（intro_similarity）
    # ============================================================

    def _calc_intro_similarity(self, docs: List[Dict]):
        """
        规则6: 序论 TF-IDF 文本相似度 → 候选关联

        使用字符 n-gram（1~3）将每篇文档的序论文本拆分为特征向量，
        计算 TF-IDF + 余弦相似度。纯统计方法，不依赖任何 AI/嵌入。

        文本来源优先级（M11 修复2）：
          1. 该研究者对应的②梗概(summary)全文（信息密度最高）
          2. 本論(thesis)序论/intro_text
          3. ③公聴会資料(presentation)全文（PPTX文本提取较完整）
          4. 本論(thesis)的 abstract
        """
        threshold = self.config.relation.intro_similarity_threshold
        max_chars = self.config.relation.intro_max_chars
        min_chars = self.config.relation.intro_min_chars
        n_min, n_max = self.config.relation.intro_n_gram_range

        # 1) 构建研究者级最佳文本查找表（M11 修复2）
        # key: (researcher, academic_year) → {text, doc_type, file_id}
        researcher_best_text = {}
        for d in docs:
            researcher = d.get("researcher")
            year = d.get("academic_year")
            if not researcher or not year:
                continue
            key = (researcher, year)

            # 提取并清洗文本（剔除数据库水印/导航/页脚噪声，M13）
            # 仅当清洗后仍是有意义的日文序论时才采用 intro，否则退回清洗过的 abstract
            intro_raw = (d.get("extra_metadata") or {}).get("intro_text", "")
            if not isinstance(intro_raw, str):
                intro_raw = ""
            intro = clean_intro_text(intro_raw) if is_meaningful_intro(intro_raw) else ""
            raw_text = intro or clean_intro_text(d.get("abstract", "") or "")
            text_len = len(raw_text) if raw_text else 0

            # 优先级：summary(3) > thesis_with_intro(2.5) > presentation(2) > thesis_no_intro(1)
            doc_type = d.get("doc_type", "")
            has_intro = bool(intro and len(intro) >= min_chars)
            if doc_type == "summary":
                priority = 3.0
            elif doc_type == "thesis" and has_intro:
                priority = 2.5
            elif doc_type == "presentation":
                priority = 2.0
            elif doc_type == "thesis":
                priority = 1.0
            else:
                priority = 0.0

            # 只保留满足最小字符数的文本
            if text_len < min_chars:
                continue

            # 取更高优先级的文本（优先级相同取更长文本）
            existing = researcher_best_text.get(key)
            if existing is None or priority > existing["priority"] or (
                    abs(priority - existing["priority"]) < 0.01 and text_len > existing["len"]):
                researcher_best_text[key] = {
                    "text": raw_text[:max_chars],
                    "priority": priority,
                    "len": text_len,
                    "doc_type": doc_type,
                    "file_id": d["id"],
                }

        # 1b) 按文档遍历，用研究者级最佳文本替换
        texts = []
        representatives = []
        valid_indices = []
        for i, d in enumerate(docs):
            researcher = d.get("researcher")
            year = d.get("academic_year")
            if not researcher or not year:
                continue
            key = (researcher, year)
            best = researcher_best_text.get(key)
            if best is None:
                continue
            representatives.append({"id": best["file_id"], "doc_type": best["doc_type"]})
            texts.append(best["text"])
            valid_indices.append(i)

        if len(valid_indices) < 2:
            self._stats["intro_similarity"] = 0
            self._print(f"  📖 序论相似: 0 条（有效序论文本不足）")
            return

        # 2) 构建 TF-IDF 特征（手工实现）
        # 对每篇文档生成字符 n-gram 向量
        def _char_ngrams(text: str, n_min: int, n_max: int) -> Counter:
            """生成字符 n-gram 计数"""
            c = Counter()
            for n in range(n_min, n_max + 1):
                for i in range(len(text) - n + 1):
                    gram = text[i:i + n]
                    c[gram] += 1
            return c

        # 同一序论可由多篇文件共用。只分词一次，但文档频率仍按原文件数加权。
        text_counts = Counter(texts)
        grams = {text: _char_ngrams(text, n_min, n_max) for text in text_counts}
        doc_freq = Counter()
        for text, copies in text_counts.items():
            for gram in grams[text]:
                doc_freq[gram] += copies
        idf_squared = {g: (math.log(len(texts) / (1 + df)) + 1) ** 2
                       for g, df in doc_freq.items()}
        norms = {text: math.sqrt(sum(v ** 2 * idf_squared[g] for g, v in counts.items()))
                 for text, counts in grams.items()}

        # 缓存仅覆盖本轮调用。保留左右顺序，使同长度展示片段的排序与原算法一致。
        @lru_cache(maxsize=8192)
        def compare_texts(left, right):
            a, b = grams[left], grams[right]
            common = set(a.keys()) & set(b.keys())
            score = 0.0
            if common and norms[left] and norms[right]:
                dot = sum(a[g] * b[g] * idf_squared[g] for g in common)
                score = dot / (norms[left] * norms[right])
            top_grams = sorted(common, key=len, reverse=True)[:5] if score >= threshold else []
            return score, top_grams

        # 每个研究者/年度只比较一次。IDF 仍按文件数加权，例外按原文件对保存。
        groups = {}
        for i, pos in enumerate(valid_indices):
            groups.setdefault(representatives[i]["id"], []).append(i)
        db = self._conn
        db.executemany("INSERT INTO intro_members VALUES(?,?)",
                       ((docs[pos]["id"], representatives[i]["id"]) for i, pos in enumerate(valid_indices)))
        excluded = self._get_existing_definitive_pairs()
        excluded.update((r[0], r[1]) for r in db.execute(
            "SELECT source_file_id,target_file_id FROM auto_relations WHERE relation_type='intro_similarity'"))
        db.executemany("INSERT INTO intro_exceptions VALUES(?,?)", excluded)

        ordered = list(groups.values())
        for k, left in enumerate(ordered):
            i = left[0]
            for right in ordered[k+1:]:
                j = right[0]
                if docs[valid_indices[i]]["researcher"] == docs[valid_indices[j]]["researcher"]:
                    continue
                score, common_grams = compare_texts(texts[i], texts[j])
                # 两组编号交错时，旧算法交换左右文本可能改变等长片段顺序。
                reverse, other = (compare_texts(texts[j], texts[i]) if left[-1] > j else (score, common_grams))
                if max(score, reverse) < threshold:
                    continue
                detail = dict(cosine_sim=round(score, 4), representatives=[representatives[i], representatives[j]],
                              threshold=threshold, top_grams=common_grams,
                              text1_preview=texts[i][:80], text2_preview=texts[j][:80])
                patch = {key: value for key, value in (("cosine_sim", round(reverse, 4)), ("top_grams", other))
                         if value != detail[key]}
                db.execute("INSERT INTO intro_matches VALUES(?,?,?,?,?,?)", (
                    representatives[i]["id"], representatives[j]["id"], json.dumps(detail, ensure_ascii=False),
                    json.dumps(patch, ensure_ascii=False), score >= threshold, reverse >= threshold))

        counted = db.execute("SELECT count(*) FROM intro_pairs").fetchone()[0]
        self._stats["intro_similarity"] = counted
        self._print(f"  📖 序论相似: {counted} 条")

    # ============================================================
    # 内部辅助
    # ============================================================

    def _insert_relation(self, src_id: int, tgt_id: int,
                          relation_type: str, confidence: str,
                          detail: dict):
        """插入一条机器关联到 auto_relations 表"""
        # 确保 src_id < tgt_id（CHECK 约束）
        if src_id > tgt_id:
            src_id, tgt_id = tgt_id, src_id
        elif src_id == tgt_id:
            return

        detail_json = json.dumps(detail, ensure_ascii=False) if detail else None

        try:
            self._conn.execute("""
                INSERT OR IGNORE INTO auto_relations
                    (source_file_id, target_file_id, relation_type, confidence, detail)
                VALUES (?, ?, ?, ?, ?)
            """, (src_id, tgt_id, relation_type, confidence, detail_json))
        except sqlite3.IntegrityError:
            pass  # 重复忽略

    def _get_existing_definitive_pairs(self) -> Set[Tuple[int, int]]:
        """获取已有确定关联的 pair 集合"""
        pairs = set()
        rows = self._conn.execute("""
            SELECT source_file_id, target_file_id FROM auto_relations
            WHERE confidence = '确定'
        """).fetchall()
        for r in rows:
            pairs.add((r[0], r[1]))
        return pairs

    def _get_existing_all_pairs(self) -> Set[Tuple[int, int]]:
        """获取已有任何关联的 pair 集合"""
        pairs = set()
        rows = self._conn.execute("""
            SELECT source_file_id, target_file_id FROM auto_relations
        """).fetchall()
        for r in rows:
            pairs.add((r[0], r[1]))
        return pairs

    @staticmethod
    def _clean_title(title: str) -> str:
        """清理标题：去标点、统一空格、小写"""
        return citations.clean_title(title)

    @staticmethod
    def _shorten_title(title: str) -> str:
        """截取标题的核心部分（取前60个字符，利于匹配）"""
        return title[:60] if title else ""

    @staticmethod
    def _extract_core_words(text: str) -> Set[str]:
        """
        提取标题的核心词

        对中日文（无空格分隔的语言），拆分为单个字符（n-gram 方式）。
        对英文，保留完整单词。
        过滤停用词、纯数字、过短的词。
        """
        words = set()
        # 提取英文单词
        for token in re.findall(r"[a-zA-Z]+", text):
            token = token.strip().lower()
            if token and len(token) >= 2 and token not in _STOP_WORDS:
                words.add(token)

        # 提取中日文字符（拆分为单个字符，过滤停用词）
        cjk_chars = re.findall(r"[\u4e00-\u9fff\u3040-\u309f\u30a0-\u30ff]", text)
        for ch in cjk_chars:
            ch_lower = ch.lower()
            if ch_lower in _STOP_WORDS:
                continue
            if len(ch_lower.strip()) >= 1:
                words.add(ch_lower)

        return words

    # ============================================================
    # 输出
    # ============================================================

    def _print(self, msg: str, err: bool = False):
        if self._quiet:
            return
        fp = __import__("sys").stderr if err else __import__("sys").stdout
        print(msg, file=fp, flush=True)

    def _print_summary(self):
        elapsed = time.time() - self._start_time
        s = self._stats
        total = sum(s.values())
        self._print("")
        self._print("=" * 50)
        self._print("📊 关联推算完成")
        self._print(f"   引用(citation):       {s['citation']}")
        self._print(f"   承接(title_succession): {s['title_succession']}")
        self._print(f"   书目耦合(bibliographic_coupling): {s['bibliographic_coupling']}")
        self._print(f"   关键词(keyword):       {s['keyword']}")
        self._print(f"   标题相似(title_similarity): {s['title_similarity']}")
        self._print(f"   序论相似(intro_similarity): {s['intro_similarity']}")
        self._print(f"   ─────────────────────")
        self._print(f"   合计:                 {total}")
        self._print(f"   耗时:                 {elapsed:.1f}s")
        self._print("=" * 50)
