"""只读检查本地扫描快照，不访问 NAS 或改写资料。"""

from collections import defaultdict
import json
import re
import unicodedata

from src.scanner.revisions import reviews
from src.database.schema import EFFECTIVE_DOCUMENTS, LEGACY_PARSE_FAILURE, normalize_year
from src.parser.reference_extractor import reference_evidence
from src.parser.front_matter import title_issue


def reference_rows(raw):
    if not raw:
        return []
    try:
        items = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(items, list):
        return None
    rows = []
    for number, item in enumerate(items, 1):
        if not isinstance(item, str):
            return None
        rows.append({"number": number, "text": item, "evidence": reference_evidence(item)})
    return rows


def reference_issues(entries):
    return sum(not item["evidence"] or item["text"].strip() != item["evidence"]
               for item in entries or [])


def _parse_issue(row):
    if row["file_size"] == 0:
        return "empty_file"
    if not row["has_metadata"] or not row["last_parsed"] or row["retry"]:
        return "pending"
    try:
        extra = json.loads(row["extra_metadata"] or "{}")
    except (ValueError, TypeError):
        return "invalid"
    if not isinstance(extra, dict):
        return "invalid"
    if extra.get("partial_pdf"):
        return "partial"
    if extra.get("has_text_layer") is False or "无可提取文本" in str(extra.get("note")):
        return "no_text"
    return None


def quality_snapshot(conn):
    """按文件返回问题。组标识为组内最小文件 ID，只在当前快照内使用。"""
    # 还没有 metadata 的活跃文件也要出现在待解析列表。
    records = conn.execute(f"""
        SELECT f.id, f.filename, f.path, f.extension, f.file_size, f.hash, f.last_parsed,
               m.id IS NOT NULL AS has_metadata, m.title, m.title_source, m.year,
               m.academic_year, m.researcher, m.doc_type, m.extra_metadata, m.references_text,
               {LEGACY_PARSE_FAILURE} AS retry
        FROM auto_files f LEFT JOIN ({EFFECTIVE_DOCUMENTS}) m ON m.id=f.id
        WHERE f.status='active'
          AND NOT EXISTS (SELECT 1 FROM overlay_exclusions x WHERE x.file_id=f.id)
        ORDER BY f.id
    """)
    documents = []
    references = []
    by_hash, by_title = defaultdict(list), defaultdict(list)
    for row in records:
        title = (row["title"] or "").strip()
        doc = {key: row[key] for key in ("id", "filename", "extension", "path", "file_size",
                                         "researcher", "doc_type", "title_source")}
        issues = {}
        doc.update(title=title, year=normalize_year(row["year"]),
                   academic_year=normalize_year(row["academic_year"]),
                   has_metadata=bool(row["has_metadata"]), issues=issues)
        documents.append(doc)
        parse = _parse_issue(row)
        if parse:
            issues["parse"] = parse
        if row["has_metadata"]:
            if doc["year"] is None:
                issues["year"] = "missing_year"
            title_key = " ".join(unicodedata.normalize("NFKC", title).split()).casefold()
            reason = title_issue(title_key)
            if reason:
                issues["title"] = reason
            entries = reference_rows(row["references_text"])
            if entries is None or entries:
                doc["ref_count"] = len(entries or [])
                doc["ref_issues"] = reference_issues(entries)
                references.append(doc)
            if entries is None or doc.get("ref_issues"):
                issues["references"] = "invalid_refs" if entries is None else "check_refs"

        digest = (row["hash"] or "").lower()
        if (row["file_size"] or 0) > 0 and re.fullmatch("[a-f0-9]{64}", digest):
            by_hash[(digest, row["file_size"])].append(doc)
            if title and "title" not in issues and parse != "pending":
                by_title[title_key].append((digest, doc))

    for group in by_hash.values():
        if len(group) > 1:
            for doc in group:
                doc["issues"]["identical"] = "same_hash"
                doc["identical"] = group[0]["id"]
    for group in by_title.values():
        if len({digest for digest, _ in group}) > 1:
            for _, doc in group:
                doc["issues"]["versions"] = "same_title"
                doc["versions"] = group[0][1]["id"]
    references.sort(key=lambda d: (d["issues"].get("references") != "invalid_refs", -d["ref_issues"], d["id"]))
    return {"references": references, "revisions": reviews(conn), "total": len(documents), "documents": [d for d in documents if d["issues"]]}
