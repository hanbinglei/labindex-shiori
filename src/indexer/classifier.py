"""
LabIndex Shiori — 子主题自动归类

基于 config.yaml 中的种子清单，对每篇文档做子主题归类：
  1. 标题/关键词/摘要命中某子主题的 keywords → 归入该子主题
  2. 一篇可命中多个子主题（允许多归类）
  3. 归不进任何子主题的标「未分類」
  4. 归类结果写回 auto_metadata.subtopic + subtopic_source

overlay 优先：人工改过的子主题（overlay_corrections.subtopic）保持不变
"""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
import json
import logging
import re
import sqlite3
from typing import Dict, List

from src.config import AppConfig, SubtopicConfig

logger = logging.getLogger(__name__)


def classify_all(config: AppConfig, *, preview=False) -> Dict:
    """
    对所有 active 文档执行子主题自动归类

    Returns:
        {"classified": int, "unclassified": int, "multi": int, "changed": int}
    """
    mode = "ro" if preview else "rw"
    uri = Path(config.database.path).resolve().as_uri() + "?mode=" + mode
    with closing(sqlite3.connect(uri, uri=True)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN" if preview else "BEGIN IMMEDIATE")
        return classify_documents(conn, config, preview=preview)


def classify_documents(conn: sqlite3.Connection, config: AppConfig, file_id: int | None = None, *, preview=False) -> Dict:
    """在调用方事务中更新指定文件或全库主题，使用与搜索相同的有效题名和关键词。"""
    stats = {"classified": 0, "unclassified": 0, "multi": 0, "changed": 0}

    # 获取所有子主题种子
    subtopics = []
    for topic in config.topics:
        for st in topic.subtopics:
            subtopics.append(st)

    if not subtopics:
        logger.warning("没有任何子主题种子配置，跳过归类")
        return stats

    # 获取所有需要归类的文档（跳过已有 overlay 修正的）
    query = """
        SELECT f.id, COALESCE(ot.corrected_value, m.title) AS title,
               COALESCE(ok.corrected_value, m.keywords) AS keywords, m.abstract,
               m.subtopic, m.subtopic_source
        FROM auto_files f
        JOIN auto_metadata m ON f.id = m.file_id
        LEFT JOIN overlay_corrections ot ON ot.file_id=f.id AND ot.field_name='title'
        LEFT JOIN overlay_corrections ok ON ok.file_id=f.id AND ok.field_name='keywords'
        WHERE f.status='active' AND NOT EXISTS (
            SELECT 1 FROM overlay_corrections os WHERE os.file_id=f.id AND os.field_name='subtopic'
        )
    """
    if file_id is not None:
        query += " AND f.id=?"
    rows = conn.execute(query, (file_id,) if file_id is not None else ()).fetchall()

    for row in rows:
        file_id = row["id"]

        title = row["title"] or ""
        try:
            keywords = json.loads(row["keywords"] or "[]")
        except (ValueError, TypeError):
            logger.warning("文件 %s 的关键词格式异常，使用题名与摘要归类", file_id)
            keywords = []
        if not isinstance(keywords, list):
            keywords = []
        keywords_text = " ".join(k for k in keywords if isinstance(k, str))
        subject = f"{title} {keywords_text}".lower()
        search_text = f"{subject} {row['abstract'] or ''}".lower()
        matched = _classify_document(search_text, subtopics, subject=subject)

        # 沿用旧库日文标识，展示语言在界面层转换。
        topic = ",".join(matched) if matched else "未分類"
        source = "classified" if matched else None
        stats["classified" if matched else "unclassified"] += 1
        stats["multi"] += int(len(matched) > 1)
        if (row["subtopic"], row["subtopic_source"]) == (topic, source):
            continue
        stats["changed"] += 1
        if not preview:
            conn.execute("UPDATE auto_metadata SET subtopic=?, subtopic_source=? WHERE file_id=?",
                         (topic, source, file_id))

    return stats


# 短词只在题名和关键词中匹配。泛指试验的方法词须与受力试验语境一同出现。
_LOADING_TEST = re.compile(r"(?:載荷|加力|圧縮|引張|曲げ|せん断|剪断|繰返し|繰り返し|疲労|座屈)(?:載荷)?(?:実験|試験)")


def _classify_document(search_text: str, subtopics: List[SubtopicConfig], *, subject: str = "") -> List[str]:
    """长词沿用原有匹配。两字日文词在题名或关键词有依据才新增归类。"""
    matched = []
    for subtopic in subtopics:
        for kw in subtopic.keywords:
            if len(kw) >= 3:
                hit = kw.lower() in search_text
            elif len(kw) == 2 and not kw.isascii():
                if kw in {"実験", "試験", "曲げ"}:
                    hit = kw in subject and bool(_LOADING_TEST.search(subject))
                elif kw == "充填":
                    # “コンクリート充填鋼管”是构件名称，单凭该名称无法判断是否研究充填。
                    hit = kw in subject.replace("充填鋼管", "")
                else:
                    hit = kw in subject
            else:
                hit = False
            if hit:
                matched.append(subtopic.name)
                break
    return matched
