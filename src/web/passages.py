"""按需定位已选版本的一个原文位置。候选只作摘录提示，不向索引或资料袋写入。"""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from threading import Lock
import math
import re
import unicodedata
from zipfile import ZipFile

_pdf_lock = Lock()
_MAX_BYTES = 64 * 1024 * 1024
_HINTS = {
    "object": ("試験体", "试件", "研究对象", "研究対象", "対象と", "specimen"),
    "quantity": ("変形角", "変位", "剛性", "耐力", "变形角", "位移", "刚度", "displacement", "stiffness"),
    "unit": ("単位", "单位", "unit", "kN", "mm", "MPa", "rad"),
    "boundary": ("境界条件", "支持条件", "固定端", "ピン支持", "边界条件", "支承条件", "铰支", "boundary", "pinned"),
    "loading": ("載荷", "加力", "荷重履歴", "加载", "loading protocol", "cyclic load"),
    "location": ("測定位置", "計測位置", "変位計", "測点", "测点", "位移计", "transducer", "gauge"),
    "limits": ("適用範囲", "適用限界", "適用外", "适用范围", "局限性", "局限于", "limitation"),
}
_NEGATIVE = re.compile(r"不明|未記載|未報告|記載なし|未报告|未说明|未标注|不适用|not (?:reported|specified)|unknown", re.I)


# 页眉、目录和图表题注能命中字段词，但通常没有足以摘录的判断。
_HEADING = re.compile(r"^(?:[\d.\s]*第?\s*\d+\s*[章節]|[図图表]\s*\d*|(?:table|fig(?:ure)?\.?)\s*\d)", re.I)
_FRAGMENT = re.compile(r"^(?:[・•\u00a7]|\d+(?:\.\d+)*\s+[^\d])|(?:[、,，:]|一覧|論文|サイクル|の参照|ください。?)$")
_ACTION = re.compile(
    r"(?:とし|した|して|である|用い|与え|求め|設け|行っ|表す|測定|計測|比較|示す|対象は|固定端支持|"
    r"为|采用|设置|定义|选取|进行了|记录|测量|"
    r"\b(?:is|are|was|were|with|used|applied|defined|measured|limited|fixed|pinned)\b)", re.I)
_VALUE = re.compile(r"\d+(?:\.\d+)?\s*(?:kn|mm|mpa|rad|n/mm|kpa|cm|m/s|hz|%)", re.I)


def supported(sentence, field):
    """宁可不推荐，也不把只有字段名、目录项或半句话当作证据。"""
    if any(mark in sentence for mark in ("免責", "●", "カタログ")):
        return False
    if _HEADING.search(sentence) or (_FRAGMENT.search(sentence) and not _VALUE.match(sentence)):
        return False
    if re.search(r"(?:\.{3}|…{2}|学会|年度.*論文|^\d+[.\d]*\)|^[:(]|研究報告集|\bvol\.)", sentence):
        if not (field == "unit" and sentence.startswith("(") and _VALUE.search(sentence)):
            return False
    if field == "unit":
        return bool(_VALUE.search(sentence) or re.search(r"(?:单位|単位|unit)\s*[:=は为]", sentence))
    if re.search(r"[一-龥ぁ-んァ-ン]", sentence):
        # 论文抽取结果常在行尾截断。缺少句末时只保留可独立理解的条件和量值。
        if not re.search(r"(?:[。.!?]|した|である|とする|とした|とす|用いた|支持|固定|ピン|載荷|計測|測定|支承|铰支|加载)$", sentence):
            return False
    if field == "limits" and not re.search(r"範囲は|範囲を|範囲内|範囲外|限界は|適用外|范围为|局限|limited|limitation is", sentence):
        return False
    if field == "location":
        if re.search(r"観測点|观测点", sentence.replace(" ", "")) and not re.search(r"変位計|測定位置|計測位置|位移计", sentence):
            return False
        if re.search("による.*測定$", sentence):
            return False
    return bool(_ACTION.search(sentence) or _VALUE.search(sentence) or
                re.search(r"(?:は|为|とする|とした|に限る|[:=])", sentence))


class Changed(Exception):
    pass


def read_section(path, expected, n):
    """在同一份字节上验证和提取，避免校验后重开路径时换稿。"""
    ext = Path(path).suffix.lower()
    if ext not in {".pdf", ".docx", ".pptx"} or n < 1 or not expected:
        raise ValueError
    with open(path, "rb") as source:
        raw = source.read(_MAX_BYTES + 1)
    if len(raw) > _MAX_BYTES:
        raise ValueError
    if sha256(raw).hexdigest() != expected:
        raise Changed
    if ext == ".pdf":
        import fitz
        with _pdf_lock, fitz.open(stream=raw, filetype="pdf") as doc:
            if doc.needs_pass or n > len(doc):
                raise ValueError
            return [(f"PDF p.{n}", doc[n-1].get_text())]
    with ZipFile(BytesIO(raw)) as archive:
        if sum(item.file_size for item in archive.infolist()) > 4 * _MAX_BYTES:
            raise ValueError
    if ext == ".docx":
        from docx import Document
        paragraphs = Document(BytesIO(raw)).paragraphs
        paragraph = paragraphs[n-1]
        heading = next((p.text for p in reversed(paragraphs[:n]) if p.style and
                        p.style.name.startswith("Heading") and p.text.strip()), "")
        return [(f"DOCX ¶{n} {heading[:100]}".strip(), paragraph.text)]
    from pptx import Presentation
    slide = Presentation(BytesIO(raw)).slides[n-1]
    return [(f"PPTX #{n} · shape {s.shape_id}", s.text) for s in slide.shapes if s.has_text_frame]


def _norm(text):
    return unicodedata.normalize("NFKC", text).casefold()


def candidates(sections, field):
    """在本次选区按 BM25 排列字段线索。保留完整原句，无明确线索时不返回候选。"""
    terms = sorted({_norm(s) for s in _HINTS[field]})
    sentences = []
    for ref, text in sections:
        for raw in re.split(r"(?<=[。！？])|(?<=\.)\s+|[\r\n]+", text):
            quote = raw.strip()
            if not 4 <= len(quote) <= 350 or _NEGATIVE.search(quote):
                continue
            normalized = _norm(quote)
            if not supported(normalized, field):
                continue
            counts = {}
            for term in terms:
                pattern = r"(?<![a-z])" + term + r"(?![a-z])" if term.isascii() else term
                matches = re.findall(pattern, normalized)
                if matches:
                    counts[term] = len(matches)
            sentences.append((ref, quote, counts))
    if not sentences:
        return []
    n = len(sentences)
    avg = sum(len(q) for _, q, _ in sentences) / n
    weights = {term: math.log((n+1)/(0.5+sum(term in c for _, _, c in sentences))) for term in terms}
    ranked = []
    for ref, quote, counts in sentences:
        if counts:
            length = 1.2 * (0.25 + 0.75 * len(quote)/avg)
            score = sum(weights[t] * 2.2 * freq / (freq+length) for t, freq in counts.items())
            ranked.append((score, dict(location=ref, quote=quote)))
    ranked.sort(key=lambda item: -item[0])
    return [item for _, item in ranked[:3]]
