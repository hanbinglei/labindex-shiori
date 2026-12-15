"""
LabIndex Shiori — Web UI (Flask 后端)

提供:
  - 検索 API (Meilisearch 検索, master key で内部呼び出し)
  - 文書詳細 / タイムライン / 関連図
  - overlay CRUD (修正 / 除外 / 関連)
  - i18n (多言語切り替え)
  - フロントエンドは master key を直接触らず、すべてこの API 経由
"""

from __future__ import annotations

from collections import Counter
from contextlib import closing
import json
import logging
import os
import re
import sqlite3
import subprocess
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urlsplit

from flask import Flask, jsonify, request, render_template, send_from_directory
from werkzeug.exceptions import BadRequest

from src.config import AppConfig, instance_key
from src.web import search, studies
from src.database.schema import EFFECTIVE_DOCUMENTS, normalize_year
from src.indexer.engine import IndexerEngine
from src.indexer import publication
from src.overlay.manager import OverlayManager
from src.relation import upgrade
from src.web.quality import quality_snapshot, reference_rows, reference_issues
from src.web.manual_edges import EdgeStoreError, edge_key, read_edges, update_edges

logger = logging.getLogger(__name__)

# -----------------------------------------------------------
# Flask アプリ初期化
# -----------------------------------------------------------
app = Flask(
    __name__,
    template_folder=os.path.join(os.path.dirname(__file__), "templates"),
    static_folder=os.path.join(os.path.dirname(__file__), "static"),
)

_config: Optional[AppConfig] = None


def _local_authority(authority, scheme):
    # 直接检查 Host 字面值，避免攻击者域名重绑定至回环地址。
    match = re.fullmatch(r"(localhost|127\.0\.0\.1|\[::1\])(?::([0-9]{1,5}))?",
                         authority, re.ASCII | re.IGNORECASE)
    if match and scheme in ("http", "https"):
        port = int(match[2]) if match[2] else (443 if scheme == "https" else 80)
        if 0 < port <= 65535:
            return scheme, match[1].lower(), port
    return None


@app.before_request
def _guard_local_requests():
    authority = _local_authority(request.environ.get("HTTP_HOST", ""), request.scheme)
    if authority is None:
        return jsonify(error="Invalid local Host"), 403
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return

    if request.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site"):
        return jsonify(error="Cross-origin request denied"), 403
    for header in ("Origin", "Referer"):
        if header not in request.headers:
            continue  # CLI 通常不发送这两个浏览器首部。
        value = request.headers[header]
        try:
            url = urlsplit(value)
            same = _local_authority(url.netloc, url.scheme) == authority
            if header == "Origin":
                same = same and value == f"{url.scheme}://{url.netloc}"
        except ValueError:
            same = False
        if not same:
            return jsonify(error="Cross-origin request denied"), 403

    # 旧 CLI 可按 URL 删除 overlay 关系，无需请求体。
    if (request.endpoint == "api_overlay_relation_remove"
            and (not request.content_type or request.is_json) and not request.get_data()):
        return
    if not request.is_json:
        return jsonify(error="Expected JSON content type"), 415
    try:
        data = request.get_json()
    except BadRequest:
        return jsonify(error="Malformed JSON"), 400
    if not isinstance(data, dict):
        return jsonify(error="Expected a JSON object"), 400


def _get_config() -> AppConfig:
    global _config
    if _config is None:
        _config = AppConfig.load()
    return _config


def _get_client():
    return IndexerEngine(_get_config())._get_client(timeout=3)


def _get_db() -> sqlite3.Connection:
    cfg = _get_config()
    conn = sqlite3.connect(cfg.database.path)
    conn.row_factory = sqlite3.Row
    return conn


# -----------------------------------------------------------
# i18n 翻訳ローダー
# -----------------------------------------------------------
_i18n_cache: Dict[str, dict] = {}
_LANGUAGES = {"ja", "en", "zh"}


def _load_i18n(lang: str) -> dict:
    if lang not in _LANGUAGES:
        raise ValueError("Unsupported language")
    if lang in _i18n_cache:
        return _i18n_cache[lang]
    root = Path(_get_config().i18n.locales_dir).resolve()
    path = (root / f"{lang}.json").resolve()
    if path.parent != root:
        raise ValueError("Invalid locale path")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        _i18n_cache[lang] = data
        return data
    except (FileNotFoundError, json.JSONDecodeError):
        if lang == "ja":
            raise
        return _load_i18n("ja")


def _tt(lang: str, *keys: str) -> str:
    """翻訳取得 (ドット区切りキー)"""
    data = _load_i18n(lang)
    for key in keys:
        if isinstance(data, dict):
            data = data.get(key, {})
        else:
            return str(data)
    return str(data) if data else ""


# -----------------------------------------------------------
# API Routes
# -----------------------------------------------------------


@app.route("/")
def index():
    """メインページ"""
    cfg = _get_config()
    default_lang = cfg.i18n.default_language if cfg.i18n.default_language in _LANGUAGES else "ja"
    return render_template("index.html", default_lang=default_lang)


def _year_counts(conn):
    """按可索引文档统计两种年份；人工修正文本与相同的整数归入同一组。"""
    counts = {"year": Counter(), "academic_year": Counter()}
    rows = conn.execute(f"""
        SELECT year, academic_year, COUNT(*) AS cnt FROM ({EFFECTIVE_DOCUMENTS})
        GROUP BY 1, 2
    """)
    for row in rows:
        for field in counts:
            year = normalize_year(row[field])
            if year is not None:
                counts[field][year] += row["cnt"]
    return counts


@app.route("/api/config")
def api_config():
    """フロントエンド設定 (サブテーマ一覧、ファイルタイプ、言語など)"""
    cfg = _get_config()
    topics_data = []
    for topic in cfg.topics:
        subtopics = []
        for st in topic.subtopics:
            subtopics.append({
                "name": st.name,
                "display_name_ja": st.display_name_ja,
                "display_name_zh": st.display_name_zh,
                "display_name_en": st.display_name_en,
            })
        topics_data.append({
            "name": topic.name,
            "subtopics": subtopics,
        })

    with closing(_get_db()) as conn:
        counts = _year_counts(conn)
        needs_upgrade = upgrade.required(conn, cfg)
        _, _, rows = search.snapshot(conn, cfg)
    return jsonify({
        "related_enabled": cfg.meilisearch.enabled,
        "relation_upgrade": needs_upgrade,
        "instance": instance_key(cfg),
        "researchers": sorted({d["researcher"] for d, _ in rows if d["researcher"]}),
        "doc_types": sorted({d["doc_type"] for d, _ in rows if d["doc_type"]}),
        "years": sorted(counts["year"]),
        "academic_years": sorted(counts["academic_year"]),
        "topics": topics_data,
        "file_types": list(cfg.scanner.supported_extensions),
        "default_lang": cfg.i18n.default_language,
        "unclassified": cfg.unclassified,
    })


@app.errorhandler(upgrade.UpgradeRequired)
def relation_upgrade_required(error):
    """拒绝会意外升级全库的修正，返回可执行的处理提示。"""
    return jsonify(status="error", message_key="overlay.upgrade", message=str(error)), 409


@app.get("/api/index-status")
def index_status():
    """用户主动核对全库。历史发布记录不能替代在线核查。"""
    cfg = _get_config()
    with closing(_get_db()) as conn:
        owner, expected, _ = search.snapshot(conn, cfg)
        generation = conn.execute("SELECT generation FROM library_state WHERE id=1").fetchone()[0]
    if not cfg.meilisearch.enabled:
        return jsonify(status="disabled", visible=len(expected), generation=generation)
    status = "offline"
    try:
        index = IndexerEngine(cfg)._get_client(timeout=3).index(cfg.meilisearch.index_name)
        actual = publication.manifest(index, owner)
        status = "ready" if actual == expected else "stale"
        with closing(_get_db()) as conn:
            if search.snapshot(conn, cfg)[:2] != (owner, expected):
                status = "stale"
    except publication.ForeignIndex:
        status = "foreign"
    except Exception as exc:
        app.logger.warning("索引未就绪 %s", type(exc).__name__)
    return jsonify(status=status, visible=len(expected), generation=generation)


@app.route("/api/studies", methods=["GET", "POST"])
def api_studies():
    try:
        with closing(_get_db()) as conn, conn:
            write = request.method == "POST"
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            selected = studies.change(conn, request.get_json()) if write else None
            return jsonify(bags=studies.snapshot(conn), selected=selected, fields=studies.FIELDS)
    except studies.Conflict:
        return jsonify(error="Conflict"), 409
    except ValueError:
        return jsonify(error="Invalid study data"), 400


@app.route("/api/search")
def api_search():
    """字面检索、相关发现与旧版兼容接口。"""
    q = request.args.get("q", "")
    filters = []
    years = {}
    for field in ("year", "academic_year"):
        values = request.args.getlist(field)
        if not values or values == [""]:
            continue
        year = normalize_year(values[0])
        if len(values) != 1 or not values[0].isascii() or not values[0].isdecimal() or year is None:
            return jsonify({"error": "Invalid year", "error_i18n_key": "search.invalid_year"}), 400
        years[field] = year
        filters.append(f"{field} = {year}")
    subtopic = request.args.get("subtopic", "")
    file_type = request.args.get("type", "")
    raw_pages = request.args.getlist("page") or ["1"]
    raw_page = raw_pages[0]
    # 在访问搜索服务前拒绝非法输入，包括溢出和重复参数。
    if (len(raw_pages) != 1 or len(raw_page) > 10 or not raw_page.isascii()
            or not raw_page.isdecimal() or not 1 <= int(raw_page) <= 2**32 - 1):
        return jsonify({"error": "Invalid page", "error_i18n_key": "search.invalid_page"}), 400
    page = int(raw_page)
    limit = 20
    if len(q) > 512:
        return jsonify(error="Invalid query"), 400
    cfg = _get_config()
    mode = request.args.get("mode")
    if mode is not None and (mode not in ("literal", "related") or len(request.args.getlist("mode")) != 1):
        return jsonify(error="Invalid search mode"), 400
    if mode != "literal" and not cfg.meilisearch.enabled:
        return jsonify(error="Related search disabled", offline=True, hits=[], total=0, pages=0), 503
    conditions = dict(years, subtopic=subtopic, extension=file_type,
                      researcher=request.args.get("researcher"), doc_type=request.args.get("doc_type"))
    if mode is not None:
        with closing(_get_db()) as conn:
            data = search.snapshot(conn, cfg)
            members = search.groups(conn) if request.args.get("view") == "study" else None
        response = search.query(cfg, data, q, conditions, mode, page, limit, members)
        if page > max(1, response["pages"]) and not response["offline"]:
            return jsonify(error="Page out of range", error_i18n_key="search.invalid_page"), 400
        return jsonify(response)

    # 旧客户端保留引擎排序、分词和分页，但必须核验同一份可见资料。
    try:
        with closing(_get_db()) as conn:
            owner, revisions, rows = search.snapshot(conn, cfg)
        index = _get_client().index(cfg.meilisearch.index_name)
        search.verify_manifest(index, owner, revisions)
        visible = {d["id"]: d for d, _ in rows}

        for key in ("subtopic", "extension", "researcher", "doc_type"):
            if value := conditions[key]:
                escaped = value.replace("\\", "\\\\").replace("'", "\\'")
                filters.append(f"{key} = '{escaped}'")

        search_params = {
            "hitsPerPage": limit,
            "page": page,
            "attributesToHighlight": ["title", "abstract"],
        }
        if filters:
            search_params["filter"] = " AND ".join(filters)

        result = index.search(q, search_params)
        hits = result["hits"]
        total = result["totalHits"]
        pages = result["totalPages"]
        if page > max(1, pages):
            return jsonify({"error": "Page out of range", "error_i18n_key": "search.invalid_page"}), 400

        docs = []
        for h in hits:
            search.verify_hit(h, owner, revisions)
            hd = visible[h["id"]]
            if not search.allowed(hd, conditions):
                raise RuntimeError("索引返回了筛选范围外的文档")
            doc = {
                "id": hd.get("id"),
                "filename": hd.get("filename", ""),
                "title": hd.get("title", ""),
                "title_source": hd.get("title_source", ""),
                "keywords": hd.get("keywords", ""),
                "keywords_source": hd.get("keywords_source", ""),
                "year": normalize_year(hd.get("year")),
                "academic_year": normalize_year(hd.get("academic_year")),
                "extension": hd.get("extension", ""),
                "subtopic": hd.get("subtopic", ""),
                "abstract": (hd.get("abstract") or "")[:200],
                "note": hd.get("note", ""),
            }
            # ハイライト
            fmt = h.get("_formatted", {})
            if fmt:
                doc["title_hl"] = fmt.get("title", doc["title"])
            docs.append(doc)

        return jsonify({
            "hits": docs,
            "total": total,
            "page": page,
            "pages": pages,
        })
    except Exception as exc:
        logger.warning("旧检索接口未通过核验或引擎不可用 %s", type(exc).__name__)
        return jsonify(hits=[], total=0, page=1, pages=0, offline=True,
                       error="Search index unavailable or out of date",
                       error_i18n_key="search.meilisearch_not_running"), 200


@app.post("/api/revisions/review")
def review_revision():
    """只改变复核状态，不自动转移旧稿的题名、排除或引用判断。"""
    payload = request.get_json()
    fid, prior, reviewed = (payload.get(k) for k in ("id", "prior_id", "reviewed"))
    if type(reviewed) is not bool or any(type(v) is not int or not 0 < v < 2**63 for v in (fid, prior)):
        return jsonify(status="invalid"), 400
    with closing(_get_db()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("""SELECT 1 FROM auto_files f JOIN revision_history h ON h.original_path=f.path
                               JOIN auto_files old ON h.file_id=old.id
                               WHERE f.id=? AND old.id=? AND old.status='archived' AND f.status='active'""",
                            (fid, prior)).fetchone():
            return jsonify(status="stale"), 409
        if reviewed:
            conn.execute("INSERT OR IGNORE INTO revision_reviews(file_id,prior_id) VALUES(?,?)", (fid, prior))
        else:
            conn.execute("DELETE FROM revision_reviews WHERE file_id=? AND prior_id=?", (fid, prior))
    return jsonify(status="ok")


@app.get("/api/quality")
def api_quality():
    with closing(_get_db()) as conn:
        conn.execute("PRAGMA query_only=ON")
        return jsonify(quality_snapshot(conn))


@app.get("/api/reference-review")
def api_reference_review():
    """按来源资料列出可核查的条目，包括旧库疑似误提的记录。"""
    with closing(_get_db()) as conn:
        rows = conn.execute(f"""
            SELECT id, title, filename, researcher, references_text
            FROM ({EFFECTIVE_DOCUMENTS}) WHERE ref_count > 0 OR references_text IS NOT NULL
            ORDER BY id
        """)
        review = []
        for row in rows:
            entries = reference_rows(row["references_text"])
            if entries == []:
                continue
            issues = reference_issues(entries)
            review.append({"id": row["id"], "title": row["title"] or row["filename"],
                           "researcher": row["researcher"], "count": len(entries or []),
                           "issues": issues, "invalid": entries is None})
    review.sort(key=lambda row: (not row["invalid"], -row["issues"], row["id"]))
    return jsonify(review)


@app.route("/api/document/<int:file_id>")
def api_document(file_id: int):
    """文書詳細"""
    conn = _get_db()
    row = conn.execute("""
        SELECT
            f.id, f.filename, f.extension, f.path, f.file_size, f.last_parsed,
            COALESCE(oc_title.corrected_value, m.title) AS title,
            COALESCE(oc_keywords.corrected_value, m.keywords) AS keywords,
            COALESCE(oc_year.corrected_value, m.year) AS year,
            COALESCE(oc_academic.corrected_value, m.academic_year) AS academic_year,
            COALESCE(oc_subtopic.corrected_value, m.subtopic) AS subtopic,
            COALESCE(oc_researcher.corrected_value, m.researcher) AS researcher,
            CASE WHEN oc_title.corrected_value IS NOT NULL THEN 'overlay' ELSE m.title_source END AS title_source,
            CASE WHEN oc_keywords.corrected_value IS NOT NULL THEN 'overlay' ELSE m.keywords_source END AS keywords_source,
            EXISTS(SELECT 1 FROM pending_index_sync p WHERE p.file_id=f.id) AS sync_pending,
            m.abstract, m.authors, m.references_text,
            m.extra_metadata
        FROM auto_files f
        JOIN auto_metadata m ON f.id = m.file_id
        LEFT JOIN overlay_corrections oc_researcher
            ON oc_researcher.file_id = f.id AND oc_researcher.field_name = 'researcher'
        LEFT JOIN overlay_corrections oc_title
            ON oc_title.file_id = f.id AND oc_title.field_name = 'title'
        LEFT JOIN overlay_corrections oc_keywords
            ON oc_keywords.file_id = f.id AND oc_keywords.field_name = 'keywords'
        LEFT JOIN overlay_corrections oc_year
            ON oc_year.file_id = f.id AND oc_year.field_name = 'year'
        LEFT JOIN overlay_corrections oc_academic
            ON oc_academic.file_id = f.id AND oc_academic.field_name = 'academic_year'
        LEFT JOIN overlay_corrections oc_subtopic
            ON oc_subtopic.file_id = f.id AND oc_subtopic.field_name = 'subtopic'
        WHERE f.id = ? AND f.status='active'
    """, (file_id,)).fetchone()

    if not row:
        conn.close()
        return jsonify({"error": "not found"}), 404

    # 除外状態
    excluded = conn.execute(
        "SELECT reason FROM overlay_exclusions WHERE file_id=?", (file_id,)
    ).fetchone()

    from src.scanner.revisions import reviews
    versions = reviews(conn, current_id=file_id)
    parsed = conn.execute("SELECT hash,parsed_at FROM successful_parses WHERE file_id=?", (file_id,)).fetchone()
    conn.close()

    # キーワードパース
    keywords_list = []
    try:
        keywords_list = json.loads(row["keywords"]) if row["keywords"] else []
    except (json.JSONDecodeError, TypeError):
        keywords_list = [row["keywords"]] if row["keywords"] else []

    # 著者パース
    authors_list = []
    try:
        authors_list = json.loads(row["authors"]) if row["authors"] else []
    except (json.JSONDecodeError, TypeError):
        authors_list = [row["authors"]] if row["authors"] else []

    # 旧数据可能是合法 JSON 对象或数字，不能传给前端作为字符串数组。
    keywords_list = [v for v in keywords_list if isinstance(v, str)] if isinstance(keywords_list, list) else []
    authors_list = [v for v in authors_list if isinstance(v, str)] if isinstance(authors_list, list) else []
    # extra_metadata から note 取得
    note = year_evidence = None
    try:
        extra = json.loads(row["extra_metadata"]) if row["extra_metadata"] else {}
        if isinstance(extra, dict):
            note = extra.get("note") if isinstance(extra.get("note"), str) else None
            if isinstance(extra.get("year_evidence"), str):
                year_evidence = extra["year_evidence"][:96]
    except (json.JSONDecodeError, TypeError):
        pass

    # ファイルサイス表示
    size_str = ""
    if row["file_size"]:
        s = row["file_size"]
        if s < 1024:
            size_str = f"{s}B"
        elif s < 1024 * 1024:
            size_str = f"{s//1024}KB"
        else:
            size_str = f"{s/(1024*1024):.1f}MB"

    return jsonify({
        "id": row["id"],
        "filename": row["filename"],
        "extension": row["extension"],
        "path": row["path"],
        "file_size": size_str,
        "parse_pending": not row["last_parsed"],
        "versions": versions,
        "last_success": dict(parsed) if parsed else None,
        "title": row["title"],
        "title_source": row["title_source"],
        "keywords": keywords_list,
        "keywords_source": row["keywords_source"],
        "year": normalize_year(row["year"]),
        "year_evidence": year_evidence,
        "academic_year": normalize_year(row["academic_year"]),
        "subtopic": row["subtopic"],
        "researcher": row["researcher"],
        "abstract": row["abstract"],
        "authors": authors_list,
        "references": reference_rows(row["references_text"]),
        "note": note,
        "excluded": bool(excluded),
        "exclude_reason": excluded["reason"] if excluded else None,
        "sync_pending": _get_config().meilisearch.enabled and bool(row["sync_pending"]),
    })


@app.route("/api/timeline")
def api_timeline():
    """默认按文档年份统计，亦可指定学年度。"""
    basis = request.args.get("basis", "year")
    if basis not in ("year", "academic_year"):
        return jsonify({"error": "Invalid timeline basis"}), 400
    with closing(_get_db()) as conn:
        counts = _year_counts(conn)[basis]
    return jsonify([{"year": year, "count": counts[year]} for year in sorted(counts)])


@app.get("/api/missing-years")
def api_missing_years():
    """显示缺少文档年份的资料，不使用学年度替代。"""
    with closing(_get_db()) as conn:
        rows = conn.execute(f"""
            SELECT id, title, filename, researcher, year, academic_year
            FROM ({EFFECTIVE_DOCUMENTS}) ORDER BY academic_year, researcher, id
        """)
        return jsonify([dict(r) for r in rows if normalize_year(r["year"]) is None])


@app.route("/api/stats")
def api_stats():
    """概要ダッシュボード：蔵書規模・抽出カバレッジ・関連数など"""
    conn = _get_db()

    def scalar(sql):
        r = conn.execute(sql).fetchone()
        return (r[0] if r and r[0] is not None else 0)

    base = f"FROM ({EFFECTIVE_DOCUMENTS}) m WHERE 1=1"
    total = scalar(f"SELECT COUNT(*) {base}")
    researchers = scalar(f"SELECT COUNT(DISTINCT researcher) {base} AND researcher != ''")
    years = _year_counts(conn)
    yr = (min(years["academic_year"], default=None), max(years["academic_year"], default=None))
    by_ext = dict(conn.execute(f"SELECT extension, COUNT(*) {base} GROUP BY extension"))
    docs_with_refs = scalar(f"SELECT COUNT(*) {base} AND ref_count > 0")
    missing_year = total - sum(years["year"].values())
    unclassified = scalar(f"SELECT COUNT(*) {base} AND (subtopic IS NULL OR subtopic IN ('未分類','未分类','unclassified','Unclassified'))")
    rel_by_type = dict(conn.execute(f"""
        WITH visible AS (SELECT id FROM ({EFFECTIVE_DOCUMENTS}))
        SELECT relation_type, COUNT(*) FROM expanded_relations a
        WHERE source_file_id IN visible AND target_file_id IN visible AND NOT EXISTS (
            SELECT 1 FROM overlay_relation_actions o WHERE o.source_file_id=a.source_file_id
            AND o.target_file_id=a.target_file_id AND o.relation_type=a.relation_type AND o.action='reject')
        GROUP BY relation_type
    """))
    relations_total = sum(rel_by_type.values())
    intro_comparisons = scalar("SELECT COUNT(*) FROM intro_matches")

    # 扫描版 PDF（无文字层）：has_text_layer=False（存于 extra_metadata）
    scanned_pdf = 0
    for r in conn.execute(
        f"SELECT extra_metadata {base} AND extension='.pdf'"):
        try:
            e = json.loads(r[0]) if r[0] else {}
            if isinstance(e, dict) and e.get("has_text_layer") is False:
                scanned_pdf += 1
        except (json.JSONDecodeError, TypeError):
            pass
    conn.close()

    return jsonify({
        "total_docs": total,
        "missing_year": missing_year,
        "researchers": researchers,
        "year_min": yr[0] if yr else None,
        "year_max": yr[1] if yr else None,
        "by_extension": by_ext,
        "docs_with_refs": docs_with_refs,
        "ref_coverage_pct": round(docs_with_refs * 100 / total, 1) if total else 0,
        "scanned_pdf": scanned_pdf,
        "unclassified": unclassified,
        "intro_comparisons": intro_comparisons,
        "relations_total": relations_total,
        "relations_by_type": rel_by_type,
    })


@app.route("/api/relations/<int:file_id>")
def api_relations(file_id: int):
    """関連文書（六層関連推算 auto_relations + 人工 overlay_relations）

    旧実装はキーワード LIKE のあいまい一致だったが、M10 で算出済みの
    高品質な関連（引用/書目結合/継承/序論類似…＋確信度）を使うよう置換。
    """
    try:
        from src.relation.engine import RelationEngine
        engine = RelationEngine(_get_config())
        rels = engine.get_relations_for_doc(file_id)
    except Exception as e:
        logger.error("Relations API error: %s", e, exc_info=True)
        return jsonify(error="relations_unavailable"), 500

    out = []
    for r in rels:
        out.append({
            "id": r["target_id"],
            "title": r["target_title"],
            "filename": r["target_filename"],
            "researcher": r.get("target_researcher"),
            "year": r.get("target_year"),
            "relation_type": r["relation_type"],
            "confidence": r["confidence"],
            "source": r["source"],
            "direction": r.get("direction"),
            "evidence_error": r.get("evidence_error", False),
            "intro": r.get("detail") if r["relation_type"] == "intro_similarity" else None,
            "citing_file_id": r.get("citing_file_id"),
            "cited_file_id": r.get("cited_file_id"),
            "citation_entry": (r["detail"] if isinstance(r.get("detail"), dict)
                               and r["detail"].get("entry_key") else None),
            "matched_ref": (r["detail"].get("matched_ref")
                            if isinstance(r.get("detail"), dict) else None),
            # 人工关联保留文字备注。
            "note": r["detail"] if isinstance(r.get("detail"), str) else None,
        })
    return jsonify(out)


@app.post("/api/overlay/citation-choice")
def api_citation_choice():
    from src.relation.citations import set_choice
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or "target_file_id" not in data:
        return jsonify(status="invalid"), 400
    citing, key, target = data.get("citing_file_id"), data.get("entry_key"), data["target_file_id"]
    if (type(citing) is not int or not 0 < citing < 2**63 or not isinstance(key, str)
            or not 1 <= len(key) <= 100
            or (target is not None and (type(target) is not int or not 0 < target < 2**63))):
        return jsonify(status="invalid"), 400
    if not set_choice(_get_config(), citing, key, target):
        return jsonify(status="stale"), 409
    return jsonify(status="ok")


@app.route("/api/overlay/<int:file_id>")
def api_overlay_get(file_id: int):
    """overlay 状態取得"""
    cfg = _get_config()
    mgr = OverlayManager(cfg)
    result = mgr.show(file_id)
    return jsonify(result)


@app.route("/api/overlay/correct", methods=["POST"])
def api_overlay_correct():
    """修正適用"""
    return _write_overlay("correct")


@app.post("/api/overlay/restore")
def api_overlay_restore():
    return _write_overlay("restore")


@app.route("/api/overlay/exclude", methods=["POST"])
def api_overlay_exclude():
    """除外"""
    return _write_overlay("exclude")


@app.route("/api/overlay/include", methods=["POST"])
def api_overlay_include():
    """復帰"""
    return _write_overlay("include")


@app.post("/api/overlay/retry")
def api_overlay_retry():
    return _write_overlay("retry")


def _write_overlay(action):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(status="error", message="Invalid request"), 400
    fid = data.get("file_id")
    if type(fid) is not int or not 0 < fid < 2**63:
        return jsonify(status="error", message="Invalid file ID"), 400
    cfg = _get_config()
    mgr = OverlayManager(cfg)
    try:
        if action == "correct":
            if not all(isinstance(data.get(k), str) for k in ("field", "value")):
                return jsonify(status="error", message="Invalid correction"), 400
            result = mgr.correct(fid, data["field"], data["value"])
        elif action == "restore":
            if not isinstance(data.get("field"), str):
                return jsonify(status="error", message="Invalid correction"), 400
            result = mgr.restore(fid, data["field"])
        elif action == "exclude":
            reason = data.get("reason", "")
            if not isinstance(reason, str):
                return jsonify(status="error", message="Invalid exclusion reason"), 400
            result = mgr.exclude(fid, reason)
        elif action == "include":
            result = mgr.include(fid)
        else:
            result = {"file_id": fid, "status": "ok"}
    except sqlite3.OperationalError as exc:
        if exc.sqlite_errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise
        return jsonify(status="error", message_key="overlay.busy"), 503
    if result["status"] != "ok":
        return jsonify(result), 400
    if not cfg.meilisearch.enabled:
        return jsonify(dict(result, local_only=True))
    if result.get("unchanged"):
        return jsonify(result)
    try:
        IndexerEngine(cfg).sync_file(fid)
    except Exception:
        logger.warning("Index sync pending for file %s", fid, exc_info=True)
        result.update(status="pending", message_key="overlay.sync_pending")
        return jsonify(result), 202
    return jsonify(result)


@app.get("/api/overlay/relation-targets/<int:file_id>")
def api_relation_targets(file_id):
    query = request.args.get("q", "").strip()
    if not query:
        return jsonify([])
    with closing(_get_db()) as conn:
        rows = conn.execute("""
            SELECT f.id, f.filename, f.path, COALESCE(o.corrected_value, m.title, f.filename) AS title
            FROM auto_files f JOIN auto_metadata m ON m.file_id=f.id
            LEFT JOIN overlay_corrections o ON o.file_id=f.id AND o.field_name='title'
            WHERE f.status='active' AND f.id!=?
              AND NOT EXISTS (SELECT 1 FROM overlay_exclusions e WHERE e.file_id=f.id)
              AND instr(lower(COALESCE(o.corrected_value, m.title, f.filename)), lower(?)) > 0
            ORDER BY title, f.path LIMIT 30
        """, (file_id, query)).fetchall()
    return jsonify([dict(row) for row in rows])


@app.get("/api/overlay/recovery")
def api_overlay_recovery():
    enabled = _get_config().meilisearch.enabled
    # 恢复和重试必须能在索引离线或目标已从检索消失时找到。
    with closing(_get_db()) as conn:
        rows = conn.execute("""
            SELECT f.id, COALESCE(o.corrected_value, m.title, f.filename) AS title,
                   f.path, (? AND p.file_id IS NOT NULL) AS pending
            FROM auto_files f
            LEFT JOIN auto_metadata m ON m.file_id=f.id
            LEFT JOIN overlay_corrections o ON o.file_id=f.id AND o.field_name='title'
            LEFT JOIN overlay_exclusions e ON e.file_id=f.id
            LEFT JOIN pending_index_sync p ON p.file_id=f.id
            WHERE (? AND p.file_id IS NOT NULL) OR (e.file_id IS NOT NULL AND f.status='active' AND m.file_id IS NOT NULL)
            ORDER BY pending DESC, title, f.path
        """, (enabled, enabled)).fetchall()
    return jsonify([dict(row) for row in rows])


@app.route("/api/overlay/relation", methods=["POST"])
def api_overlay_relation_add():
    """関連追加"""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(status="error", message="Invalid request"), 400
    cfg = _get_config()
    mgr = OverlayManager(cfg)
    result = mgr.add_relation(data.get("file_id_a"), data.get("file_id_b"),
                              data.get("type", "related"), data.get("note", ""))
    return jsonify(result), 200 if result["status"] == "ok" else 400


@app.route("/api/overlay/relation/<int:relation_id>", methods=["DELETE"])
def api_overlay_relation_remove(relation_id: int):
    """関連削除"""
    cfg = _get_config()
    mgr = OverlayManager(cfg)
    result = mgr.remove_relation(relation_id)
    return jsonify(result)


def _file_path_in_scope(file_id) -> Optional[str]:
    """
    取 file_id 对应的原始路径，并校验其在 SCAN_ROOTS 范围内。
    只接受 file_id（从 DB 查路径），不接受任意路径输入 → 防越权打开任意文件。
    返回安全路径或 None。
    """
    try:
        fid = int(file_id)
    except (TypeError, ValueError):
        return None
    conn = _get_db()
    row = conn.execute("SELECT path FROM auto_files WHERE id=? AND status='active'", (fid,)).fetchone()
    conn.close()
    if not row or not row["path"]:
        return None
    path = row["path"]
    abs_path = os.path.normcase(os.path.realpath(path))
    for root in _get_config().scan_roots:
        abs_root = os.path.normcase(os.path.realpath(root))
        try:
            if os.path.commonpath([abs_root, abs_path]) == abs_root:
                return path
        except ValueError:
            continue  # 不同盘符或不同 UNC 共享
    return None


@app.post("/api/studies/passage")
def study_passage():
    """仅对现有资料袋中的有效文件读取用户选定的位置。"""
    from src.web import passages
    data = request.get_json()
    try:
        fid = studies.number(data, "file_id")
        bid = studies.number(data, "bag_id")
        n = studies.number(data, "number")
        field = studies.text(data, "field", 30)
        if field not in studies.FIELDS:
            raise ValueError
    except ValueError:
        return jsonify(error="invalid"), 400
    with closing(_get_db()) as conn:
        row = conn.execute("""SELECT f.hash,f.path FROM auto_files f
            JOIN study_members m ON m.file_id=f.id JOIN study_bags b ON b.id=m.bag_id
            WHERE f.id=? AND b.id=? AND m.included=1 AND b.archived=0 AND f.status='active'
            AND NOT EXISTS (SELECT 1 FROM overlay_exclusions WHERE file_id=f.id)""", (fid,bid)).fetchone()
    if not row or not row["hash"] or data.get("hash") != row["hash"]:
        return jsonify(error="changed"), 409
    try:
        path = _file_path_in_scope(fid)
        if not path or path != row["path"]:
            return jsonify(error="unavailable"), 404
        sections = passages.read_section(path, row["hash"], n)
        options = passages.candidates(sections, field)
    except passages.Changed:
        return jsonify(error="changed"), 409
    except Exception as exc:
        app.logger.warning("读取选段失败 #%s %s", fid, type(exc).__name__)
        return jsonify(error="unavailable"), 422
    return jsonify(options=options)


@app.route("/api/open-file", methods=["POST"])
def api_open_file():
    """原ファイルを既定アプリで開く（ローカル・読み取り専用閲覧）"""
    path = _file_path_in_scope(request.get_json().get("file_id"))
    if not path:
        return jsonify({"status": "error", "message": "file not found or out of scope"}), 400
    if not os.path.exists(path):
        return jsonify({"status": "error", "error_i18n_key": "detail.file_unreachable",
                        "message": "file not accessible (NAS offline?)"}), 200
    try:
        os.startfile(path)  # Windows 既定アプリで開く
        return jsonify({"status": "ok"})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route("/api/reveal-file", methods=["POST"])
def api_reveal_file():
    """エクスプローラーでファイルの場所を開いて選択表示"""
    path = _file_path_in_scope(request.get_json().get("file_id"))
    if not path:
        return jsonify({"status": "error", "message": "file not found or out of scope"}), 400
    if not os.path.exists(path):
        return jsonify({"status": "error", "error_i18n_key": "detail.file_unreachable",
                        "message": "file not accessible (NAS offline?)"}), 200
    try:
        # explorer /select は終了コード 1 を返すことがあるが正常動作（チェックしない）
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        return jsonify({"status": "ok"})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route("/api/i18n/<lang>")
def api_i18n(lang: str):
    """翻訳 JSON 取得"""
    if lang not in _LANGUAGES:
        return jsonify(error="Unsupported language"), 404
    try:
        data = _load_i18n(lang)
        return jsonify(data)
    except (OSError, ValueError, RuntimeError):
        logger.exception("Failed to read locale %s", lang)
        return jsonify(error="Cannot load language file"), 500


@app.route("/api/researcher/<name>")
def api_researcher(name: str):
    """研究者の文書と、関連文書の年度による分類"""
    try:
        from src.relation.engine import RelationEngine
        cfg = _get_config()
        engine = RelationEngine(cfg)
        return jsonify(engine.get_researcher_profile(name))
    except Exception as e:
        logger.error("Researcher API error: %s", e, exc_info=True)
        return jsonify({"error": str(e)}), 500


# -----------------------------------------------------------
# API: Lineage (M11: 研究系譜図)
# -----------------------------------------------------------


@app.route("/api/lineage")
def api_lineage():
    """系譜図データ（M11 重做）：研究者×年度の集約ノードと研究者間エッジ"""
    try:
        from src.relation.engine import RelationEngine
        cfg = _get_config()
        engine = RelationEngine(cfg)

        conn = _get_db()

        # 全ノード：ファイル→研究者ごとに集約
        rows = conn.execute(f"""
            SELECT id, researcher, academic_year, title, subtopic, filename, extension, degree
            FROM ({EFFECTIVE_DOCUMENTS}) WHERE researcher IS NOT NULL AND academic_year IS NOT NULL
            ORDER BY CAST(academic_year AS INTEGER), researcher, id
        """).fetchall()
        rows = [dict(r, academic_year=normalize_year(r["academic_year"])) for r in rows
                if normalize_year(r["academic_year"]) is not None]
        file_labels = {r["id"]: r["filename"] for r in rows}

        # 集約：researcher + academic_year → ノード
        node_map = {}  # key: (researcher, year) → node
        node_list = []
        for r in rows:
            key = (r["researcher"], r["academic_year"])
            if key not in node_map:
                n = {
                    "id": len(node_list),
                    "researcher": r["researcher"],
                    "academic_year": r["academic_year"],
                    "degree": r["degree"],
                    "file_count": 0,
                    "file_ids": [],
                    "titles": [],
                    "subtopics": set(),
                    "extensions": set(),
                }
                node_map[key] = n
                node_list.append(n)
            n = node_map[key]
            n["file_count"] += 1
            n["file_ids"].append(r["id"])
            if r["title"]:
                n["titles"].append(r["title"])
            if r["subtopic"]:
                n["subtopics"].add(r["subtopic"])
            if r["extension"]:
                n["extensions"].add(r["extension"])

        # 排序：按 academic_year 升序
        node_list.sort(key=lambda n: (n["academic_year"], n["researcher"]))

        # 收集年份列表
        years_set = set()
        for n in node_list:
            if n["academic_year"]:
                years_set.add(n["academic_year"])
        years = sorted(years_set)

        # 研究者名+年 → subtopics のルックアップ（エッジの色付け用）
        node_subtopics = {}
        for n in node_list:
            node_subtopics[(n["researcher"], n["academic_year"])] = n["subtopics"]

        # 研究者間エッジ：ファイルレベルの関連を研究者レベルに集約
        file_edges = engine.get_all_relations(include_overlay=True)

        # file_id → (researcher, year) のルックアップ
        file_to_node = {}
        for r in rows:
            file_to_node[r["id"]] = (r["researcher"], r["academic_year"])

        edge_set = {}  # 仅合并端点、方向、类型、来源、置信度均相同的证据。
        for e in file_edges:
            # 引用的排序存储键不代表方向；仅使用引文记录中的实际端点。
            directed = e.get("citing_file_id") is not None and e.get("cited_file_id") is not None
            src_key = file_to_node.get(e["citing_file_id"] if directed else e["source_file_id"])
            tgt_key = file_to_node.get(e["cited_file_id"] if directed else e["target_file_id"])
            if not src_key or not tgt_key:
                continue
            # 不保留自己对自己的边
            if src_key == tgt_key:
                continue

            rel_type = "citation" if directed else e["relation_type"]
            if rel_type == "intro_similarity" and src_key > tgt_key:
                src_key, tgt_key = tgt_key, src_key
            source = e["source"]
            detail = e.get("detail") if isinstance(e.get("detail"), dict) else {}
            edge_key = (src_key, tgt_key, rel_type, directed, source, e["confidence"], detail.get("status"))
            if edge_key not in edge_set:
                # 计算共有子主题（用于边缘颜色）
                src_st = node_subtopics.get(src_key, set())
                tgt_st = node_subtopics.get(tgt_key, set())
                shared = src_st & tgt_st
                # 取第一个有意义的子主题作为颜色标记
                raw_topic = "unclassified"
                for st in shared:
                    if st and st not in ("未分類", "未分类", "unclassified", "Unclassified"):
                        raw_topic = st
                        break
                if raw_topic == "unclassified" and shared:
                    raw_topic = "unclassified"
                # 多值标签（如 "grout_filling,loading_test"）取第一个
                shared_topic = raw_topic.split(",")[0].strip() if raw_topic else "unclassified"
                # keyword/title_similarity 按重合关键词质量决定是否上色
                if rel_type in ("keyword", "title_similarity"):
                    overlap_kws = detail.get("overlap_keywords", []) or []
                    overlap_words = detail.get("overlap_words", []) or []
                    all_kws = overlap_kws + overlap_words
                    # 过滤通用实验类关键词
                    generic_kws = ["実験", "試験", "試験体", "載荷", "図", "データ",
                                   "結果", "検討", "比較", "解析", "計算", "測定",
                                   "評価", "特性", "供試体", "実験体", "ケース",
                                   "test", "data", "specimen", "case", "sample"]
                    meaningful = [kw for kw in all_kws if not any(g in kw for g in generic_kws)
                                  and len(kw) > 1]
                    if not meaningful:
                        shared_topic = ""
                edge_set[edge_key] = {
                    "source_researcher": src_key[0],
                    "source_year": src_key[1],
                    "target_researcher": tgt_key[0],
                    "target_year": tgt_key[1],
                    "relation_type": rel_type,
                    "confidence": e["confidence"],
                    "source": source,
                    "direction": "cites" if directed else e.get("direction"),
                    "detail": e.get("detail", {}),
                    "strength": 0,
                    "file_pairs": 0,
                    "evidence": [],
                    "shared_topic": shared_topic,
                }
            cur = edge_set[edge_key]
            cur["file_pairs"] += 1
            if rel_type == "intro_similarity":
                # 同一研究者年度只有一份代表文本。旧库没有来源 ID 时也不累加文件数。
                if cur["strength"]:
                    continue
                ids = [item.get("id") for item in detail.get("representatives", [])
                       if isinstance(item, dict) and type(item.get("id")) is int]
                if len(ids) != 2 or {file_to_node.get(fid) for fid in ids} != {src_key, tgt_key}:
                    ids = []
            else:
                ids = [e["citing_file_id"], e["cited_file_id"]] if directed else [
                    e["source_file_id"], e["target_file_id"]]
            cur["strength"] += 1
            cur["evidence"].append({
                "files": [{"id": fid, "filename": file_labels[fid]} for fid in ids],
                "matched_ref": detail.get("matched_ref"),
                "match_kind": detail.get("match_kind"),
                "reference_file_id": detail.get("reference_file_id"),
                "score": detail.get("cosine_sim", detail.get("jaccard", detail.get("dice"))),
                "shared_refs": detail.get("shared_refs"),
                "marker": detail.get("marker"),
                "keywords": detail.get("overlap_keywords") or detail.get("overlap_words"),
                "note": e.get("detail") if source == "overlay" else None,
                "error": e.get("evidence_error", False),
            })

        conn.close()

        # 传递闭包剪枝：A→B + B→C 已存在 ⇒ A→C 是冗余
        # 只对"候选"（未升级的keyword/title_similarity）做剪枝
        edge_items = list(edge_set.items())
        adj = {}
        for e_key, e_data in edge_items:
            src = (e_data["source_researcher"], e_data["source_year"])
            tgt = (e_data["target_researcher"], e_data["target_year"])
            if src != tgt:
                adj.setdefault(src, set()).add(tgt)
        redundant_keys = set()
        for e_key, e_data in edge_items:
            if (e_data.get("confidence") != "候选" or e_data["source"] != "auto"
                    or e_data["relation_type"] not in ("keyword", "title_similarity")):
                continue
            src = (e_data["source_researcher"], e_data["source_year"])
            tgt = (e_data["target_researcher"], e_data["target_year"])
            if src == tgt:
                continue
            mids = adj.get(src, set())
            for mid in mids:
                if mid == src or mid == tgt:
                    continue
                if mid in adj and tgt in adj[mid]:
                    redundant_keys.add(e_key)
                    break
        for k in redundant_keys:
            del edge_set[k]

        # set→list
        for n in node_list:
            n["subtopics"] = list(n["subtopics"])
            n["extensions"] = list(n["extensions"])

        # 图上手动连线与文档证据并存，保留互引与候选关联的来源。
        for me in _load_manual_edges():
            e_key = (me["source"], me["source_year"], me["target"], me["target_year"], "manual")
            edge_set[e_key] = {
                "source_researcher": me["source"],
                "source_year": me["source_year"],
                "target_researcher": me["target"],
                "target_year": me["target_year"],
                "relation_type": "manual",
                "source": "manual",
                "direction": None,
                "confidence": me.get("confidence", "候选"),
                "shared_topic": "",
                "strength": 1,
            }

        return jsonify({
            "researcher_nodes": node_list,
            "researcher_edges": list(edge_set.values()),
            "years": years,
        })
    except Exception as e:
        logger.error("Lineage API error: %s", e, exc_info=True)
        return jsonify({"error": str(e)}), 500


# -----------------------------------------------------------
# API: Lineage 手动编辑（添加/删除研究者级连线）
# -----------------------------------------------------------
def _get_manual_edges_path() -> Path:
    return Path(_get_config().project_root) / "data" / "manual_lineage_edges.json"


def _load_manual_edges() -> list:
    return read_edges(_get_manual_edges_path())


@app.errorhandler(EdgeStoreError)
def _manual_edges_error(error):
    logger.error("Manual edge storage error", exc_info=True)
    return jsonify(error=str(error)), 500


@app.route("/api/lineage/manual-edges")
def api_lineage_manual_edges():
    return jsonify(_load_manual_edges())


@app.route("/api/lineage/edge", methods=["POST", "DELETE"])
def api_lineage_edit_edge():
    try:
        key = edge_key(request.get_json())
    except ValueError as exc:
        return jsonify(error=str(exc)), 400

    status = update_edges(_get_manual_edges_path(), key, remove=request.method == "DELETE")
    return jsonify(status=status)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
