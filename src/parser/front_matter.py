"""PDF、Word、PowerPoint 共用的封面识别。只使用原文和文档标题属性。"""

from calendar import monthrange
from datetime import date
import re
import unicodedata

from src.parser.reference_extractor import is_reference_header
from src.parser.text_cleaning import is_placeholder_title


_BODY = re.compile(
    r"^(?:第\s*[一二三四五六七八九十\d]+\s*章|\d+\.\d+(?:\.\d+)*\s|"
    r"(?:1[.、]?\s*)?(?:はじめに|序論|緒言|研究背景|Introduction(?:\s*[:.]|$))|"
    r"本章では|本論文を作成|謝\s*辞|参考文献|引用文献|References\b|"
    r"目次$|目錄$|目录$|付録|Appendix\b|ご清聴|Thank you\b|"
    r"キーワード|Keywords?\b|Abstract\b|(?:要旨|概要|梗概)(?:\s|:|$))", re.I)
_FRAGMENT = re.compile(r"(?:の|に|を|と|が|に関する|における|に対する|とした|を用いた|を有する|による)$")
_HEADER = re.compile(
    r"^(?:Vol\.?\s*\d|No\.?\s*\d|第\d+[巻卷号]|pp?\.?\s*\d|"
    r"日本建築学会(?:大会|.*支部|.*論文集)|日本鋼構造協会|構造工学論文集|Summaries of Technical|"
    r">\s*|指導教[員官授]|主査|副査|学籍番号|氏名|所属|正会員|学生会員|"
    r".*研究室\s+|.*(?:大学院|工学部|研究室|学科|専攻)$|(?:修士|博士|卒業)論文(?:梗概|発表会)?$|"
    r"(?:昭和|平成|令和|\d{4})\s*(?:元|\d+)?\s*年(?:度\s*(?:$|修士|博士|卒業|卒論|修論)|\s*\d+月)|"
    r"(?:提出|発表|発行|出版|受付|受理|投稿|原稿|日付|Date|Published)\s*(?:年月日|日|年)?\s*[:\d])", re.I)


def _normal(text):
    return " ".join(unicodedata.normalize("NFKC", text or "").split())


def title_issue(title):
    """资料检查与解析共用同一套可疑题名判据。"""
    title = _normal(title)
    if not title:
        return "untitled"
    if is_placeholder_title(title) or re.fullmatch(
            r"(?:スライド|slide|untitled|document|プレゼンテーション|presentation|タイトル|"
            r"powerpoint presentation|ppt|default|无题)\s*\d*|<[\da-f]{16,}>|"
            r"(?:Microsoft Word|Microsoft PowerPoint)\s*[-–].+|.*\.(?:docx?|pptx?|pdf)", title, re.I):
        return "placeholder"
    if re.fullmatch(r"[\d\s.,+−\-‐–—()％%/]+", title):
        return "numbers"
    if _HEADER.match(title):
        return "placeholder"
    if _BODY.match(title):
        return "chapter"
    if len(title) >= 10 and _FRAGMENT.search(title):
        return "fragment"
    return None


def _lines(text):
    # 不让后面的正文段落或单独成行的参考文献日期进入候选。
    for index, raw in enumerate((text or "")[:3000].splitlines()):
        if index >= 32:
            break
        line = _normal(raw)
        if not line:
            continue
        if _BODY.match(line) or is_reference_header(line):
            break
        yield raw.strip(), line


def _candidate(line):
    # 日期字段不能成为标题，包含 Date、Year 等词的正常标题仍可保留。
    label = _LABEL.match(line)
    if label and _year(line[label.end():], True) is not None:
        return False
    return (len(line) <= 240
            and not re.search(r"[。！？]|[.!?]$|(?:受付|受理|投稿日|原稿締切)", line)
            and not title_issue(line) and not _MONTH.fullmatch(line)
            and _year(line, False) is None)


def extract_title(text, property_title="", *, minimum=8):
    """优先有效标题属性。仅有明确断行线索时续接相邻标题行。"""
    prop = _normal(property_title)
    if len(prop) >= minimum and _candidate(prop):
        return " ".join(property_title.split()), "annotated"

    lines = list(_lines(text))
    for i, (raw, line) in enumerate(lines):
        if not 4 <= len(line) <= 240 or title_issue(line) not in (None, "fragment"):
            continue
        # “形式”等名词也可能是完整题名的结尾，须有相邻的研究题名后半句佐证。
        compound = (line.endswith("形式") and i + 1 < len(lines)
                    and re.search(r"の.+(?:挙動|研究|検討|性能)$", lines[i + 1][1]))
        if _FRAGMENT.search(line) or compound:
            for tail, part in lines[i + 1:i + 3]:
                if (not re.search(r"[ぁ-んァ-ヶ一-龠]", part) or not 2 <= len(part) <= 160
                        or title_issue(part) not in (None, "fragment")
                        or re.search(r"[。:：]|(?:教授|准教授|助教)$", part)
                        or (not _FRAGMENT.search(part) and not _candidate(part))):
                    break
                # 简短、仅含汉字的姓名与标题后半句难以区分。
                if (re.fullmatch(r"[一-龠]{1,4}\s+[一-龠]{1,4}", part)
                        or (re.fullmatch(r"[一-龠]{2,4}", part)
                            and not re.search(r"(研究|検討|分析|評価|挙動|耐力|性能|特性|実験|解析)$", part))):
                    break
                raw += tail
                line += part
                if not _FRAGMENT.search(line):
                    break
            if _FRAGMENT.search(line):
                continue
        if len(line) >= minimum and _candidate(line):
            return raw, "inferred"
    return None, "inferred"


# 和历以实际改元日为界。只有年、月时，只要该期间与年号有效期相交即可。
_ERAS = {
    "昭和": (date(1926, 12, 25), date(1989, 1, 7)),
    "平成": (date(1989, 1, 8), date(2019, 4, 30)),
    "令和": (date(2019, 5, 1), date.max),
}
_LABEL = re.compile(
    r"^(?:(?:提出|発表|発行|出版|刊行|公表)(?:年月日|年月|年|日)?|日付|"
    r"Date\b|Published\b(?:\s+on)?|Publication date\b|Year\b)\s*:?\s*", re.I)
_JAPANESE = re.compile(
    r"(?:(昭和|平成|令和)(元|\d{1,2})|(\d{4}))年(?:(\d{1,2})月(?:(\d{1,2})日)?)?")
_NUMERIC = re.compile(r"(\d{4})([./-])(\d{1,2})(?:\2(\d{1,2}))?")
_MONTH = re.compile(
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"
    r"\s+(?:(\d{1,2}),\s*)?(\d{4})", re.I)


def _year(value, labelled):
    """只匹配完整日期行或明确的日期字段，不从句中截取四位数字。"""
    value = value.strip("() ")
    compact = value.replace(" ", "")
    era = month = day = None
    if match := _MONTH.fullmatch(value):
        day, year = match.groups()
        month = 1 + "jan feb mar apr may jun jul aug sep oct nov dec".split().index(value[:3].lower())
    elif match := _JAPANESE.fullmatch(compact):
        era, number, year, month, day = match.groups()
        if era:
            year = _ERAS[era][0].year + (1 if number == "元" else int(number)) - 1
    elif match := _NUMERIC.fullmatch(compact):
        year, _, month, day = match.groups()
    elif labelled and re.fullmatch(r"\d{4}", value):
        year = value
    else:
        return None

    year = int(year)
    if not 1950 <= year <= date.today().year + 1:
        return None
    try:
        start = date(year, int(month or 1), int(day or 1))
    except ValueError:
        return None
    if era:
        last_month = int(month or 12)
        end = start if day else date(year, last_month, monthrange(year, last_month)[1])
        first, last = _ERAS[era]
        if start > last or end < first:
            return None
    return year


def extract_year(text):
    """优先明确的提交、发表或出版日期。同一优先级有多个年份时保留空值。"""
    labelled, standalone = {}, {}
    for raw, line in _lines(text):
        if len(raw) > 96 or len(line) > 64:
            continue
        label = _LABEL.match(line)
        year = _year(line[label.end():] if label else line, bool(label))
        if year:
            (labelled if label else standalone).setdefault(year, raw)
    dates = labelled or standalone
    if len(dates) == 1:
        return next(iter(dates.items()))
    return None, None
