"""
LabIndex Shiori — 参考文献提取（共享模块）

PDF / DOCX / PPTX 三种解析器统一调用本模块，避免各写一套、互不一致。

=== 为什么重写（M12）===
旧实现（pdf_parser._extract_references）有两个致命问题：
  1. 倒序窗口 bug：`_MAX_SECTIONS_FOR_REFS=30` 只从全文「最后 30 行」往前
     找「参考文献」标题。但一篇论文的参考文献列表本身就有几十上百行，
     标题离文末往往 50~200 行，根本扫不到 → 直接返回 None。
     旧库中 1013 篇 PDF 仅 21 篇存有参考文献。实际漏提率需核对原件。
  2. 标题/编号匹配过严：要求「参考文献」独占一行，无法容忍 PDF 文本层
     常见的字间空格（「参 考 文 献」）、标题后跟内容、全角编号等。

=== 本模块策略 ===
按章节收集独立的参考文献区段，识别正文与目录边界。编号仅在判断时归一化，
保留原文用于显示和人工选择键。旧库可在重算时排除明显混入的章节与致谢。

=== 只读 ===
  本模块只处理已提取出的纯文本字符串，不碰任何文件。
"""

from __future__ import annotations

import re
import unicodedata
from typing import List, Optional

# ============================================================
# 参考文献章节标题
# ============================================================
_HEADER = re.compile(
    r"^(?:第[〇一二三四五六七八九十百\d]+章)?"
    r"(?:参考文献|引用文献|参照文献|references?|bibliography)"
    r"(?:[(/]?(?:references?|bibliography|参考文献|引用文献)\)?)?$"
)
_LEADING = re.compile(r"^[\s\d.)(・\-—■◆●○【\[\]]*")
_END = re.compile(r"^(?:謝辞|感謝|付録|附録|appendix|あとがき|結語|おわりに|著者略歴|略歴|acknowledg(?:e)?ments?)")
# 1.1) 是引文编号，1.1 和 1.1.2 是正文小节。日期 2018.11 也不能作为编号切开。
_ENTRY = re.compile(r"^\s*(?:\[\s*\d+(?:\.\d+)?\s*\]|\(\s*\d+(?:\.\d+)?\s*\)|"
                    r"(?:文\s*)?\d+(?:\.\d+)?\s*\)|\d{1,3}\.(?!\d))")
_SECTION = re.compile(r"^(?:第\s*[〇一二三四五六七八九十百\d]+\s*章|"
                      r"\d{1,2}(?:\.\d{1,2})+(?=\s|[ぁ-んァ-ヶ一-龥])|"
                      r"(?:図|表)\s*\d+(?=\s|[.ー\-])|目\s*次$)")
_TRAILING = re.compile(r"\s+(?:(?:謝\s*辞|付\s*録|附\s*録)(?:\s|$)|第\s*[〇一二三四五六七八九十百\d]+\s*章|(?:図|表)\s*\d+\s)")
_PAGE = re.compile(r"^[-－—―\s]*\d{1,3}[-－—―\s]*$")
_INLINE_NUMBER = re.compile(r"(?<=\s)(?:[［\[](\d{1,3})[］\]]|(\d{1,3})[）)])(?=\s|[^\d])")
_AUTHOR_YEAR = re.compile(r"[（(]\s*(?:18|19|20)\d{2}[a-z]?\s*[）)]", re.I)
_YEAR = re.compile(r"(?:18|19|20)\d{2}|(?:昭和|平成|令和)\d+年|https?://|doi\s*:", re.I)


def _normal(line: str) -> str:
    return unicodedata.normalize("NFKC", line.strip())


def _compact(line: str) -> str:
    return re.sub(r"\s+", "", _LEADING.sub("", _normal(line))).lower()


def is_reference_header(line: str) -> bool:
    """只接受完整标题，排除短正文句子及带页码的目次。"""
    if not line or len(line.strip()) > 48:
        return False
    return bool(_HEADER.fullmatch(_compact(line).rstrip(":】]").removesuffix(".")))


def _is_end_section(line: str) -> bool:
    return bool(_SECTION.match(_normal(line)) or
                (len(line.strip()) <= 30 and _END.match(_compact(line))))


def reference_evidence(raw: str) -> str:
    """仅供关联和质量检查。旧库条目原文及其人工选择键保持不变。"""
    if not isinstance(raw, str):
        return ""
    text = raw.strip()
    if not text or _is_end_section(text) or re.match(r"^[.．・…]{2,}", text):
        return ""
    text = _TRAILING.split(text, maxsplit=1)[0].rstrip()
    if len(re.sub(r"\s+", "", text)) < 8 or _PAGE.fullmatch(text):
        return ""
    return text


def _split_numbered(text):
    """同一行挤入多条时，仅在前条含书目信号且编号连续时拆分。"""
    first = re.match(r"(?:\[(\d{1,3})\]|(\d{1,3})\))", _normal(text))
    if not first:
        return [text]
    number = int(first[1] or first[2])
    start = 0
    items = []
    for marker in _INLINE_NUMBER.finditer(text):
        if int(marker[1] or marker[2]) != number + 1:
            continue
        previous = text[start:marker.start()].strip()
        if _YEAR.search(_normal(previous)):
            items.append(previous)
            start = marker.start()
            number += 1
    return items + [text[start:]]


def _parse_entries(lines: List[str]) -> List[str]:
    """有编号的跨页续行跟随前条。无编号区段要求至少有一处书目信号。"""
    numbered, plain = [], []
    for line in lines:
        line = line.strip()
        if not line or _PAGE.fullmatch(line):
            continue
        parts = _TRAILING.split(line, maxsplit=1)
        text = parts[0].strip()
        if _ENTRY.match(_normal(text)):
            numbered.append(text)
        elif numbered:
            numbered[-1] += " " + text
        else:
            plain.append(text)
        if len(parts) > 1:
            break

    if numbered:
        return [item for block in numbered for item in _split_numbered(block)
                if reference_evidence(item)]
    # 作者（年份）位于首行时，保留年号之后的题名与跨行出版信息。
    if plain and _AUTHOR_YEAR.search(plain[0]):
        refs = []
        for line in plain:
            if _AUTHOR_YEAR.search(line):
                refs.append(line)
            else:
                refs[-1] += " " + line
        return [item for item in refs if reference_evidence(item)]
    # 文献表无编号时只保留含年号、DOI 或网址的条目，并拼回前面的折行。
    refs, pending = [], []
    for line in plain:
        pending.append(line)
        if _YEAR.search(_normal(line)):
            text = " ".join(pending)
            if reference_evidence(text):
                refs.append(text)
            pending.clear()
    return refs


def extract_references(full_text: str) -> Optional[List[str]]:
    """每章可有独立的参考文献，重复页眉不丢弃先前条目。"""
    refs = []
    section = None
    for line in (full_text or "").splitlines():
        # 导出 PDF 偶尔将标题和第一条编号合为一行。
        inline = re.match(r"^\s*(参\s*考\s*文\s*献|引用文献|references?)\s*[:：]?\s*(.+)$", line, re.I)
        first = inline.group(2) if inline and _ENTRY.match(_normal(inline.group(2))) else ""
        if first or is_reference_header(line):
            if section:
                refs.extend(_parse_entries(section))
            section = [first] if first else []
        elif section is not None:
            if _is_end_section(line):
                refs.extend(_parse_entries(section))
                section = None
            else:
                section.append(line)
    if section:
        refs.extend(_parse_entries(section))
    return refs or None


def extract_references_from_paragraphs(paragraphs: List[str]) -> Optional[List[str]]:
    """
    DOCX 专用入口：直接接受段落列表（每段已是一行），逻辑与 extract_references 一致。
    """
    if not paragraphs:
        return None
    return extract_references("\n".join(paragraphs))
