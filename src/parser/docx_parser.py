"""
LabIndex Shiori — DOCX 解析器

抽取标题、关键词、正文、参考文献、年份、作者。
与 PDF 解析器共享关键词标注逻辑。
只读保障: 仅 open(path, 'rb')
"""

from __future__ import annotations

import logging
import re
from typing import Dict, List, Optional

from src.parser.pdf_parser import (
    _KEYWORD_PATTERNS,
    _STOPWORDS,
    _extract_keywords,
    _parse_authors,
)
from src.parser.front_matter import extract_title, extract_year
from src.parser.reference_extractor import extract_references_from_paragraphs

logger = logging.getLogger(__name__)


def parse_docx(file_path: str) -> Dict:
    """
    解析 DOCX 文件，返回结构化元数据

    Returns:
        dict: title, title_source, keywords, keywords_source,
              abstract, year, authors, references, note
    """
    from docx import Document

    doc = Document(file_path)

    # --- 提取全部段落文本 ---
    items = [p for p in doc.paragraphs if p.text.strip()]
    paragraphs = [p.text for p in items]
    full_text = "\n".join(paragraphs)

    # 只看开头段落，避免把文末引用和正文中的年号带入封面。
    cover = "\n".join(paragraphs[:24])
    heading = next((p.text for p in items[:12] if p.style and p.style.style_id == "Title"), "")
    title, title_source = extract_title(heading, doc.core_properties.title)
    if title is None:
        title, title_source = extract_title(cover)

    if not full_text.strip():
        return {
            "title": title,
            "title_source": title_source,
            "keywords": None,
            "keywords_source": None,
            "abstract": None,
            "year": None,
            "authors": None,
            "references": None,
            "note": "DOCX 文件无可提取文本",
        }

    # --- 关键词 ---
    keywords, kw_source = _extract_keywords(full_text)

    # --- 摘要 ---
    abstract = None
    for i, p in enumerate(paragraphs):
        if re.match(r"^(概要|Abstract|要旨|梗概)", p.strip()):
            # 取接下来的段落直到下一个章节标题
            abs_parts = []
            for j in range(i + 1, min(i + 10, len(paragraphs))):
                if re.match(r"^(1\.|Ⅰ|参考文献|References)", paragraphs[j].strip()):
                    break
                abs_parts.append(paragraphs[j])
            if abs_parts:
                abstract = " ".join(abs_parts)[:2000]
            break

    # 兜底：没找到摘要章节则取正文前2000字符
    if abstract is None and paragraphs:
        body = " ".join(p for p in paragraphs[:50] if len(p) > 10)
        if len(body) > 50:
            abstract = body[:2000]

    # --- 序论/引言文本（用于 intro_similarity）---
    intro_text = None
    for i, p in enumerate(paragraphs):
        if re.match(r"^(1[．.．]?\s*)?(序論|緒言|はじめに|まえがき|序章|Introduction)", p.strip()):
            intro_parts = []
            for j in range(i + 1, min(i + 50, len(paragraphs))):
                if re.match(r"^(2[．.．]|第)", paragraphs[j].strip()):
                    break
                intro_parts.append(paragraphs[j])
            if intro_parts:
                intro_text = " ".join(intro_parts)[:2000]
            break
    if intro_text is None and paragraphs:
        intro_text = " ".join(p for p in paragraphs[:50] if len(p) > 10)[:2000]
    if intro_text and len(intro_text) < 50:
        intro_text = None

    # --- 年份 ---
    year, evidence = extract_year(cover)

    # --- 作者（从 DOCX 内置属性获取）---
    author = doc.core_properties.author
    authors = _parse_authors(author) if author else None

    # --- 参考文献（统一走 reference_extractor，全文正序、放宽匹配）---
    references = extract_references_from_paragraphs(paragraphs)

    return {
        "title": title,
        "title_source": title_source,
        "keywords": keywords,
        "keywords_source": kw_source,
        "abstract": abstract,
        "year": year,
        "authors": authors,
        "references": references,
        "note": None,
        "extra": {"intro_text": intro_text, "year_evidence": evidence},
    }
