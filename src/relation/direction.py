"""按查询端点解释引文；旧库的排序键只能定位文件对。"""

import json
import logging

logger = logging.getLogger(__name__)


def direction_fields(citing, cited, viewpoint, *, citation=True):
    """返回绝对端点和相对方向；一般关联没有引用方向。"""
    direction = None
    if citation:
        direction = "unknown" if citing is None else (
            "cites" if citing == viewpoint else "cited_by"
        )
    return {"direction": direction, "citing_file_id": citing, "cited_file_id": cited}


def auto_views(row, viewpoint):
    """每个有证据的方向各返回一次；旧 detail 仍按原样公开。"""
    try:
        views = list(_parse_views(row, viewpoint))
        yield from views
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        logger.warning("关联证据格式异常，文件 ID %s", viewpoint, exc_info=True)
        yield {"detail": None, "evidence_error": True, "confidence": "候选",
               **direction_fields(None, None, viewpoint, citation=row["relation_type"] == "citation")}


def _parse_views(row, viewpoint):
    detail = json.loads(row["detail"]) if row["detail"] else None
    if detail is not None and not isinstance(detail, dict):
        raise ValueError("无效的关联证据")
    if detail:
        for field in ("representatives", "overlap_keywords", "overlap_words", "citation_edges"):
            if field in detail and not isinstance(detail[field], list):
                raise ValueError("无效的关联证据列表")
        for field in ("overlap_keywords", "overlap_words"):
            if any(not isinstance(item, str) for item in detail.get(field, [])):
                raise ValueError("无效的重叠关键词")
        if any(not isinstance(item, dict) or type(item.get("id")) is not int
               for item in detail.get("representatives", [])):
            raise ValueError("无效的代表文件")
    citation = row["relation_type"] == "citation"
    if citation and isinstance(detail, dict) and detail.get("citation_edges"):
        seen = set()
        for edge in detail["citation_edges"]:
            if "reference_file_id" in edge and not (
                isinstance(edge.get("candidates"), list) and
                all(isinstance(c, dict) and type(c.get("id")) is int for c in edge["candidates"])
            ):
                raise ValueError("无效的引用候选")
            # 相同的单一命中只展示一次；歧义条目始终独立供确认。
            identity = (edge["citing_file_id"], edge["cited_file_id"], edge.get("matched_ref"))
            if edge.get("status") == "unique" and identity in seen:
                continue
            seen.add(identity)
            yield {
                "detail": edge,
                "confidence": "确定" if edge["cited_file_id"] else "候选",
                **direction_fields(edge["citing_file_id"], edge["cited_file_id"], viewpoint),
            }
    else:
        view = {"detail": detail, **direction_fields(None, None, viewpoint, citation=citation)}
        if citation:
            view["confidence"] = "候选"
        yield view


def overlay_view(row, viewpoint):
    """citing_file_id 为空或旧库缺列时，只能确认两端之间有引用。"""
    kind = row["relation_type"]
    citing = row["citing_file_id"] if "citing_file_id" in row.keys() else None
    if kind not in ("cites", "cited_by"):
        return {"relation_type": kind, **direction_fields(None, None, viewpoint, citation=False)}
    cited = None
    if citing is not None:
        cited = row["file_id_b"] if citing == row["file_id_a"] else row["file_id_a"]
    fields = direction_fields(citing, cited, viewpoint)
    return {"relation_type": fields["direction"] if citing is not None else "citation", **fields}
