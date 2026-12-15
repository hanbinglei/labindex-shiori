"""同一可见集合上的字面检索与相关发现。只在内存保留最近一份快照。"""
from threading import Lock
import logging
import unicodedata

from src.indexer.engine import IndexerEngine
from src.indexer import publication

FIELDS = ("title", "keywords", "abstract", "authors", "researcher", "filename")
_lock = Lock()
_cache = None


def fold(value):
    return unicodedata.normalize("NFKC", value or "").casefold()


def snapshot(db, cfg):
    global _cache
    # 先锁再开始短读事务，网络请求期间不持有 SQLite 锁。
    with _lock, db:
        db.execute("BEGIN")
        token = db.execute("SELECT token FROM search_version WHERE id=1").fetchone()[0]
        owner = publication.library_id(db)
        key = (cfg, owner, token)
        if _cache is None or _cache[0] != key:
            docs = IndexerEngine(cfg)._build_documents(db)
            revisions = publication.stamp(db, docs)
            rows = [(doc, tuple(fold(doc[field]) for field in FIELDS)) for doc in docs]
            _cache = key, (owner, revisions, rows)
        return _cache[1]


def allowed(doc, filters):
    for field, value in filters.items():
        if not value:
            continue
        if field == "subtopic":
            if value not in doc[field]:
                return False
        elif doc[field] != value:
            return False
    return True


def snippet(value, word, offset):
    # NFKC 可改变字符数。仅对当前页定位原文，保留全半角及组合字符。
    if len(value) <= 120:
        return value
    lo, hi = 0, len(value)
    while lo < hi:
        mid = (lo + hi) // 2
        if len(fold(value[:mid])) <= offset:
            lo = mid + 1
        else:
            hi = mid
    start = max(0, lo - 32)
    end = min(len(value), lo + len(word) + 55)
    return ("…" if start else "") + value[start:end] + ("…" if end < len(value) else "")


def result(row, words):
    doc, fields = row
    item = {k: doc[k] for k in ("id", "title", "title_source", "keywords", "keywords_source",
                               "extension", "filename", "year", "academic_year", "subtopic",
                               "researcher", "doc_type")}
    item["matches"] = []
    for word in words:
        names = [name for name, text in zip(FIELDS, fields) if word in text]
        if names:
            name = names[0]
            offset = fields[FIELDS.index(name)].index(word)
            item["matches"].append({"term": word, "fields": names,
                                    "excerpt": snippet(doc[name], word, offset)})
    if len(item["matches"]) < len(words):
        item["related_reason"] = "partial" if item["matches"] else "engine_only"
    return item


def groups(db):
    """只取归属。不把资料袋的名称、角色或阅读笔记加入搜索字段。"""
    return list(db.execute("""SELECT b.id,b.name,m.file_id,m.role
            FROM study_bags b JOIN study_members m ON m.bag_id=b.id
            WHERE b.archived=0 AND m.included=1 ORDER BY b.id,m.file_id"""))


def grouped_hits(rows, hits, words, memberships, start, limit):
    visible = {doc["id"]: doc for doc, _ in rows}
    by_file, folders = {}, {}
    for bid, name, fid, role in memberships:
        if fid not in visible:
            continue
        by_file.setdefault(fid, []).append(bid)
        folders.setdefault(bid, {"name": name, "members": []})["members"].append((fid, role))
    # 保留原来文件的排序。同一文件可归属多个研究，独立文件保留独立入口。
    ordered = {}
    for row in hits:
        fid = row[0]["id"]
        for bid in by_file.get(fid, [None]):
            ordered.setdefault((bid, None if bid else fid), []).append(row)
    output = []
    for (bid, _), matches in list(ordered.items())[start:start+limit]:
        folder = folders.get(bid, {"name": "", "members": []})
        ids = {doc["id"] for doc, _ in matches}
        attached = []
        for fid, role in folder["members"]:
            if fid not in ids:
                doc = visible[fid]
                attached.append(dict(id=fid, title=doc["title"] or doc["filename"],
                                     role=role or doc["doc_type"]))
        output.append(dict(bag_id=bid, name=folder["name"], attached=attached,
                           matches=[result(row, words) for row in matches]))
    return output, len(ordered)


def verify_manifest(index, owner, revisions):
    if publication.manifest(index, owner) != revisions:
        raise RuntimeError("搜索服务与当前资料版本不一致")


def verify_hit(hit, owner, revisions):
    fid = hit["id"]
    if (fid not in revisions or hit.get("shioriLibrary") != owner
            or hit.get("shioriRevision") != revisions[fid]):
        raise RuntimeError("查询期间索引发生变化")
    return fid


def query(cfg, data, q, filters, mode, page, limit, memberships=None):
    owner, revisions, rows = data
    words = tuple(dict.fromkeys(fold(q).split()))
    literal, others = [], {}
    for row in rows:
        doc, fields = row
        if not allowed(doc, filters):
            continue
        if all(any(word in text for text in fields) for word in words):
            literal.append(row)
        elif mode == "related":
            others[doc["id"]] = row
    offline = False
    if mode == "literal":
        def rank(row):
            fields = row[1]
            exact = bool(words) and set(fields[0].split()) == set(words)
            return (not exact, *(-sum(w in fields[i] for w in words) for i in (0, 1, 2, 5)), row[0]["id"])
        hits = sorted(literal, key=rank)
    else:
        hits = []
        if others:
            try:
                engine = IndexerEngine(cfg)
                index = engine._get_client(timeout=3).index(cfg.meilisearch.index_name)
                verify_manifest(index, owner, revisions)
                response = index.search(" ".join(words), {
                    "limit": len(rows), "attributesToRetrieve": ["id", "shioriLibrary", "shioriRevision"]})
                for hit in response["hits"]:
                    fid = verify_hit(hit, owner, revisions)
                    if fid in others:
                        hits.append(others[fid])
            except Exception as exc:
                logging.getLogger(__name__).warning("相关检索暂不可用: %s", type(exc).__name__)
                hits, offline = [], True
    start = (page - 1) * limit
    if memberships is not None:
        page_groups, count = grouped_hits(rows, hits, words, memberships, start, limit)
        return dict(mode=mode, page=page, pages=(count+limit-1)//limit, total=len(hits),
                    literal_total=len(literal), offline=offline, groups=page_groups, group_total=count,
                    hits=[])
    return dict(mode=mode, page=page, pages=(len(hits)+limit-1)//limit, total=len(hits),
                literal_total=len(literal), offline=offline,
                hits=[result(row, words) for row in hits[start:start+limit]])
