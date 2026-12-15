"""按参考文献条目记录所有题名命中，人工选择独立于机器重算。"""

import hashlib
import json
import re
from collections import Counter, defaultdict
from contextlib import closing
import sqlite3

from src.database.schema import EFFECTIVE_DOCUMENTS
from src.parser.reference_extractor import reference_evidence
from src.parser.text_cleaning import is_placeholder_title


CHOICE_DDL = """
CREATE TABLE IF NOT EXISTS overlay_citation_choices (
    citing_file_id INTEGER NOT NULL REFERENCES auto_files(id) ON DELETE CASCADE,
    entry_key TEXT NOT NULL,
    target_file_id INTEGER NOT NULL REFERENCES auto_files(id) ON DELETE CASCADE,
    PRIMARY KEY (citing_file_id, entry_key)
)
"""


def clean_title(title):
    title = re.sub(r"[、。，．,．!！?？;；:：\"\"''「」『』【】（）()\[\]【】《》〈〉]", " ", title)
    return re.sub(r"\s+", " ", title).strip().lower()


def load_documents(conn):
    """只取库内可见文件的题名和引文，不访问文件路径。"""
    docs = []
    for row in conn.execute(f"""
        SELECT id, filename, path, COALESCE(title,'') AS title, references_text
        FROM ({EFFECTIVE_DOCUMENTS}) ORDER BY id
    """):
        doc = dict(row)
        try:
            refs = json.loads(doc["references_text"] or "[]")
        except (ValueError, TypeError):
            refs = []
        doc["references_text"] = refs if isinstance(refs, list) else []
        docs.append(doc)
    return docs


_ENTRY_VERSION = 2
_NOT_TITLE = re.compile(r"^(?:第\s*[一二三四五六七八九十\d]+\s*章|\d+[.．]\d+|"
                        r"\d+[)）]|本章では|本論文を作成|謝\s*辞|参考文献)")
_CJK = r"ぁ-んァ-ヶ一-龥々ー"
_WRAP_SPACE = re.compile(rf"(?<=[{_CJK}])\s+(?=[{_CJK}])")


def _title_score(title, ref, min_len):
    if title in ref:
        return 1.0 if len(title) >= min_len else len(title) / len(ref)
    if len(title) > 60 and min_len <= 60 and title[:60] in ref:
        return 0.9 * 60 / len(ref)
    return 0.0


def _match_kind(title, ref):
    if title == ref:
        return "exact"
    if title not in ref:
        return "prefix"
    # 题名截断在助词或单词中间时，即使文件唯一也需要人工核实。
    start = ref.index(title)
    end = start + len(title)
    if ((start and not ref[start - 1].isspace()) or
            (end < len(ref) and not ref[end].isspace()) or
            title.endswith(("の", "に", "を", "と", "が", "で")) or
            re.match(r"\s+(of|for|and|with|in|on|to)\b", ref[end:])):
        return "fragment"
    return "title"


def match_entries(docs, rules, choices=None):
    titles = []
    for d in docs:
        title = clean_title(d["title"] or "")
        if title:
            generic = is_placeholder_title(d["title"]) or _NOT_TITLE.match(d["title"].strip())
            titles.append((d, title, _WRAP_SPACE.sub("", title), generic))
    min_len = rules.citation_min_title_match_len
    threshold = rules.citation_title_similarity_threshold
    for doc in docs:
        occurrences = Counter()
        for index, raw_text in enumerate(doc["references_text"], 1):
            if not isinstance(raw_text, str):
                continue
            occurrences[raw_text] += 1
            digest = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
            key = f"{digest}.{occurrences[raw_text]}"
            selected = (choices or {}).get((doc["id"], key))
            evidence = reference_evidence(raw_text)
            ref = clean_title(evidence)
            if len(ref) < min_len and selected is None:
                continue
            original = clean_title(raw_text) if selected is not None else ""
            compact = _WRAP_SPACE.sub("", ref)
            candidates = []
            for target, title, folded, generic in titles:
                if target["id"] == doc["id"]:
                    continue
                # 旧人工选择仍需能在原条目里匹配，标题修改后不可盲目继承。
                if target["id"] == selected and len(original) >= min_len:
                    score = _title_score(title, original, min_len)
                    if score and score >= threshold:
                        candidates.append({**_candidate(target, score), "match_kind": "manual"})
                        continue
                if generic or len(ref) < min_len:
                    continue
                score = _title_score(title, ref, min_len)
                if score and score >= threshold:
                    kind = _match_kind(title, ref)
                    if len(title) < min_len:
                        kind = "fragment"
                elif len(folded) >= min_len and folded in compact and threshold <= 1:
                    # 日文 PDF 断行插入空格，只作为待核对候选。
                    score, kind = 1.0, "wrapped"
                else:
                    continue
                candidates.append({**_candidate(target, score), "match_kind": kind})
            if candidates:
                yield {"reference_file_id": doc["id"], "entry_key": key,
                       "reference_number": index, "matched_ref": raw_text, "candidates": candidates}


def _candidate(target, score):
    return {"id": target["id"], "title": target["title"], "filename": target["filename"],
            "path": target["path"], "score": round(score, 3)}


def rebuild(conn, rules, *, legacy=False):
    conn.execute(CHOICE_DDL)
    choices = {(a, k): b for a, k, b in conn.execute(
        "SELECT citing_file_id,entry_key,target_file_id FROM overlay_citation_choices")}
    pairs = defaultdict(list)
    for entry in match_entries(load_documents(conn), rules, choices):
        citing = entry["reference_file_id"]
        ids = [c["id"] for c in entry["candidates"]]
        selected = choices.get((citing, entry["entry_key"]))
        if selected in ids:
            status = "confirmed"
        elif (len(ids) == 1 and selected is None and
              entry["candidates"][0]["match_kind"] in ("exact", "title")):
            status, selected = "unique", ids[0]
        else:
            status, selected = "pending", None
        for candidate in entry["candidates"]:
            fid = candidate["id"]
            if selected is not None and selected != fid:
                continue
            pairs[tuple(sorted((citing, fid)))].append({
                **entry, "match_kind": candidate["match_kind"], "status": status, "has_choice": (citing, entry["entry_key"]) in choices, "score": candidate["score"],
                "citing_file_id": citing if selected else None, "cited_file_id": selected,
            })

    existing = conn.execute("""
        SELECT id,source_file_id,target_file_id,detail FROM auto_relations WHERE relation_type='citation'
    """).fetchall()
    for rid, a, b, old in existing:
        if (a, b) in pairs:
            continue
        if legacy:
            # 缺少可复查证据的旧边只保留为无方向候选。
            try:
                evidence = json.loads(old or "{}")
            except ValueError:
                evidence = {}
            # v1 已有可复算证据，不再保留误识别的自动候选。
            if isinstance(evidence, dict) and evidence.get("entry_version") in (1, _ENTRY_VERSION):
                conn.execute("DELETE FROM auto_relations WHERE id=?", (rid,))
                continue
            detail = {"entry_version": _ENTRY_VERSION, "matched_ref": evidence.get("matched_ref")
                      if isinstance(evidence, dict) else None}
            conn.execute("UPDATE auto_relations SET confidence='候选', detail=? WHERE id=?",
                         (json.dumps(detail, ensure_ascii=False), rid))
        else:
            conn.execute("DELETE FROM auto_relations WHERE id=?", (rid,))

    for (a, b), edges in pairs.items():
        detail = {**edges[0], "entry_version": _ENTRY_VERSION, "citation_edges": edges}
        confidence = "确定" if any(e["cited_file_id"] for e in edges) else "候选"
        conn.execute("""
            INSERT INTO auto_relations(source_file_id,target_file_id,relation_type,confidence,detail)
            VALUES (?,?,'citation',?,?) ON CONFLICT(source_file_id,target_file_id,relation_type)
            DO UPDATE SET confidence=excluded.confidence,detail=excluded.detail
        """, (a, b, confidence, json.dumps(detail, ensure_ascii=False)))
    return sum(len({(e["reference_file_id"], e["matched_ref"]) for e in edges})
               for edges in pairs.values())


def read_snapshot(path, rules):
    """浏览旧库时只在内存快照上兼容旧引文，禁止 GET 迁移用户数据。"""
    from pathlib import Path
    conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        sql = f"""SELECT 1 FROM auto_relations WHERE relation_type='citation' AND
                 CASE WHEN json_valid(detail) THEN json_extract(detail,'$.entry_version') END IS NOT {_ENTRY_VERSION} LIMIT 1"""
        if conn.execute(sql).fetchone():
            temp = sqlite3.connect(":memory:")
            temp.row_factory = sqlite3.Row
            with closing(conn):
                conn.backup(temp)
            conn = temp
            with conn:
                rebuild(conn, rules, legacy=True)
        conn.execute("PRAGMA query_only=ON")
        return conn
    except Exception:
        conn.close()
        raise


def set_choice(config, citing, key, target):
    """在同一写事务内验证当前条目、保存或撤销选择、刷新引用边。"""
    with closing(sqlite3.connect(config.database.path, timeout=60)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN IMMEDIATE")
        from src.relation.upgrade import require_current
        require_current(conn, config)
        conn.execute(CHOICE_DDL)
        if target is None:
            result = conn.execute("DELETE FROM overlay_citation_choices WHERE citing_file_id=? AND entry_key=?",
                                  (citing, key))
            if not result.rowcount:
                return False
        else:
            docs = load_documents(conn)
            # 提交时重新核对这一篇的引文，避免接受详情页打开后已失效的候选。
            for doc in docs:
                if doc["id"] != citing:
                    doc["references_text"] = []
            entry = next((e for e in match_entries(docs, config.relation) if e["entry_key"] == key), None)
            if not entry or target not in [c["id"] for c in entry["candidates"]]:
                return False
            a, b = sorted((citing, target))
            if conn.execute("""SELECT 1 FROM overlay_relation_actions WHERE source_file_id=?
                               AND target_file_id=? AND relation_type='citation' AND action='reject'""",
                            (a, b)).fetchone():
                return False
            conn.execute("""INSERT INTO overlay_citation_choices VALUES (?,?,?)
                            ON CONFLICT(citing_file_id,entry_key) DO UPDATE
                            SET target_file_id=excluded.target_file_id""", (citing, key, target))
        rebuild(conn, config.relation)
        return True
