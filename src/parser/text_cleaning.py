"""
LabIndex Shiori — 文本清洗（序论/正文用）

去除从数据库下载 PDF 时混入的「非论文内容」噪声：
  - 学会数据库水印：Architectural Institute of Japan / NII-Electronic Library Service
  - 数据库网站导航：RECENTLY ADDED / ADVANCED SEARCH / Search History ...
  - 书店/出版页脚：※価格は全て税込み / ISBNコード / ○○円 / ○○ページ ...

=== 为什么需要（M13）===
intro_similarity 关联曾爆出 89414 条（占全部关联 98%），其中 34163 条
cosine≥0.9。排查发现这些文档的 intro_text 几乎完全相同——内容正是上述
数据库水印（如「Architectural Institute of Japan NII-Electronic Library
Service」出现 1600+ 次）。即同一数据库来源的论文共享相同页眉/页脚，被
误判为「序论高度相似」。本模块在序论文本进入 TF-IDF 之前先清洗掉这些噪声。

纯规则，只处理字符串，不碰文件。
"""

from __future__ import annotations

import re
from typing import Optional

# 噪声短语（大小写不敏感）。命中即从文本中删除。
_NOISE_PATTERNS = [
    # 学会/数据库水印
    r"Architectural\s+Institute\s+of\s+Japan",
    r"NII[-\s]?Electronic\s+Library\s+Service",
    r"J[-\s]?STAGE",
    r"CiNii",
    # 数据库网站界面/导航
    r"RECENTLY\s+ADDED",
    r"ADVANCED\s+SEARCH",
    r"New\s+Search",
    r"Last\s+Search",
    r"Search\s+History",
    r"Search\s+Help",
    r"RSS\s+FEEDS?",
    r"SUBMIT(?:\s+PUBLICATION)?",
    r"DOWNLOAD",
    # 书店/出版社页脚
    r"※?\s*価格は(?:全て)?税込み?(?:です)?[。．]?",
    r"情報交流(?:正)?会員価格[:：]?",
    r"ISBN\s*コード[:：]?\s*[\d\-]+",
    r"ISBN[:：]?\s*[\d\-]+",
    r"第\s*\d+\s*版",
    r"第\s*\d+\s*刷",
    r"\d[\d,]*\s*円",
    r"\d+\s*ページ",
    r"\d+(?:\.\d+)?\s*kg",
    r"\d+％?\s*引",
]

_NOISE_RE = re.compile("|".join(_NOISE_PATTERNS), re.IGNORECASE)

# 判定「有效序论」所需的最少日文字符（汉字/平假名/片假名）数。
# 清洗后若日文内容过少，视为无效序论文本（多半整段都是水印/英文导航）。
_MIN_JP_CHARS = 12
_JP_RE = re.compile(r"[一-鿿぀-ゟ゠-ヿ]")


def clean_intro_text(text: Optional[str]) -> str:
    """删除数据库水印/导航/页脚噪声，归一空白。返回清洗后的文本（可能为空串）。"""
    if not text:
        return ""
    t = _NOISE_RE.sub(" ", text)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def is_meaningful_intro(text: Optional[str], min_jp_chars: int = _MIN_JP_CHARS) -> bool:
    """清洗后是否仍是有意义的日文序论（日文字符数达标），用于过滤纯水印文本。"""
    cleaned = clean_intro_text(text)
    if not cleaned:
        return False
    return len(_JP_RE.findall(cleaned)) >= min_jp_chars


# 只过滤独占整行的机构页眉和软件占位值。标题中提到机构本身是合法的。
_PLACEHOLDERS = {
    "architectural institute of japan", "日本建築学会", "国土技術政策総合研究所資料",
    "nii-electronic library service", "powerpoint プレゼンテーション",
    "microsoft powerpoint", "microsoft word",
}


def is_placeholder_title(text: str) -> bool:
    compact = " ".join((text or "").split()).casefold()
    return compact in _PLACEHOLDERS or compact.endswith(".vwx")
