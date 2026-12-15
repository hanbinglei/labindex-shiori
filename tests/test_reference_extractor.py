"""
reference_extractor 的本地单元测试（不依赖 NAS / 不读真实文件）。

合成日文论文文本，覆盖研究室常见参考文献格式，重点回归旧实现的两个 bug：
  - 「30 行倒序窗口」：参考文献标题在文末、前面隔着大段正文也能提取
  - 标题/编号匹配过严：字间空格、全角编号、土木学会编号等

运行：
    cd 到项目根（含 src/ 的目录），执行
    python tests/test_reference_extractor.py
或  python -m unittest tests.test_reference_extractor
"""

import os
import sys
import unittest

# 允许从项目根直接运行：把项目根加入 import 路径
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from src.parser.reference_extractor import (  # noqa: E402
    extract_references,
    extract_references_from_paragraphs,
    is_reference_header,
)


def _body(n_lines: int) -> str:
    """生成一段足够长的正文，用于把参考文献标题推到远离文首/文末以外的位置。"""
    return "\n".join(f"これは本文の{i}行目であり、実験と解析について述べる。" for i in range(n_lines))


class TestPdfTail(unittest.TestCase):
    def test_page_limit_tail_and_gap(self):
        import fitz
        import tempfile
        from src.parser.pdf_parser import parse_pdf
        with tempfile.TemporaryDirectory() as tmp:
            for length in (201, 240):
                with self.subTest(length=length), fitz.open() as pdf:
                    file = os.path.join(tmp, f"{length}.pdf")
                    for i in range(length):
                        page = pdf.new_page()
                        if i == 0:
                            page.insert_text((40, 40), "Research title and test paper")
                        if i == length - 1:
                            page.insert_text((40, 40), "References\n1) A. Author: First original paper, 2020\n"
                                                       "2) B. Author: Second original paper, 2021")
                    pdf.save(file)
                    data = parse_pdf(file)
                    self.assertEqual(len(data["references"]), 2)
                    self.assertTrue(data["note"])
                    self.assertEqual(data["extra"]["partial_pdf"]["head"], 200)
                    self.assertNotIn("First original", data["abstract"] or "")
                    self.assertFalse(parse_pdf(file, length)["note"])


class ReferenceBoundaries(unittest.TestCase):
    def test_inline_header_fullwidth_and_one_numbered_wrap(self):
        refs = extract_references("参考文献：１．２）松尾ほか：構造実験に関する研究\n\n"
                                  "― 87 ―\n論文集，2020.11\n第２章　実験計画\n試験体一覧")
        self.assertEqual(refs, ["１．２）松尾ほか：構造実験に関する研究 論文集，2020.11"])

    def test_false_headers_and_table_of_contents(self):
        for text in ("参考文献に示す", "参考文献 12", "参考文献……15", "Reference temperature",
                     "参考文献\n2.1　研究背景\n2.2　実験概要\n第3章　力学挙動"):
            with self.subTest(text=text):
                self.assertIsNone(extract_references(text + "\n文中で報告された事例（2018）"))

    def test_multiple_reference_sections_and_numbered_body(self):
        refs = extract_references("参考文献\n1.1）超高強度鋼の力学特性，2015\n"
                                  "2.1　実験計画\n測定は２０１５年に実施した。\n"
                                  "第２章　参考文献\n［１］鋼管柱の弾塑性挙動，2019\n図12 モデル図\n謝辞")
        self.assertEqual(refs, ["1.1）超高強度鋼の力学特性，2015", "［１］鋼管柱の弾塑性挙動，2019"])

    def test_inline_consecutive_and_author_year_wrapping(self):
        self.assertEqual(extract_references("参考文献\n1) 実験と解析の報告，2018.11 2）鋼管構造の実験，2020"),
                         ["1) 実験と解析の報告，2018.11", "2）鋼管構造の実験，2020"])
        self.assertEqual(extract_references("References\nSmith (2019). A study of\nsteel beams. Journal X.\n"
                                           "Wang (2020). Cyclic loading."),
                         ["Smith (2019). A study of steel beams. Journal X.", "Wang (2020). Cyclic loading."])
        self.assertEqual(extract_references("参考文献\n[1] 鋼構造設計規準\n2020"), ["[1] 鋼構造設計規準 2020"])

    def test_word_paragraphs_and_publisher_placeholders(self):
        from docx import Document
        from src.parser.docx_parser import parse_docx
        from src.parser.pdf_parser import _extract_title
        from src.parser.pptx_parser import _extract_pptx_title
        import tempfile
        title = "Mechanical properties of steel beams"
        publisher = "Architectural Institute of Japan"
        self.assertEqual(_extract_title(publisher + "\n" + title, publisher), (title, "inferred"))
        self.assertEqual(_extract_pptx_title(title, "PowerPoint プレゼンテーション"), (title, "inferred"))
        with tempfile.TemporaryDirectory() as tmp:
            doc = Document()
            doc.core_properties.title = publisher
            for line in (title, "参考文献", "1) A. Study of steel joints", "2021.11", "謝辞", "謝意を表する"):
                doc.add_paragraph(line)
            path = os.path.join(tmp, "source.docx")
            doc.save(path)
            data = parse_docx(path)
            self.assertEqual(data["title"], title)
            self.assertEqual(data["references"], ["1) A. Study of steel joints 2021.11"])


class TestReferenceHeader(unittest.TestCase):
    def test_plain_header(self):
        self.assertTrue(is_reference_header("参考文献"))
        self.assertTrue(is_reference_header("引用文献"))
        self.assertTrue(is_reference_header("References"))
        self.assertTrue(is_reference_header("REFERENCES"))

    def test_spaced_header(self):
        # PDF 文本层常见的字间空格
        self.assertTrue(is_reference_header("参 考 文 献"))
        self.assertTrue(is_reference_header("参　考　文　献"))  # 全角空格

    def test_numbered_and_combined_header(self):
        self.assertTrue(is_reference_header("5. 参考文献"))
        self.assertTrue(is_reference_header("参考文献（References）"))

    def test_not_header(self):
        # 正文句子不应误判
        self.assertFalse(is_reference_header("参考文献に示すように本研究では多くの既往研究を踏まえた"))
        # 目次条目不应误判
        self.assertFalse(is_reference_header("参考文献 …………………………… 15"))
        self.assertFalse(is_reference_header("本論文の構成について述べる"))


class TestExtractReferences(unittest.TestCase):
    def test_window_regression_refs_at_end(self):
        """核心回归：参考文献标题在文末、前面隔着 150 行正文，旧实现会漏，新实现应提取。"""
        text = _body(150) + "\n参考文献\n" + "\n".join([
            "1) 佐藤一郎: CFT 柱の耐震性能に関する研究, 構造工学論文集, 2015.",
            "2) 山田太郎: グラウト充填の影響, 日本建築学会, 2016.",
            "3) 鈴木花子: 接合部の力学挙動, 鋼構造年次論文報告集, 2017.",
        ])
        refs = extract_references(text)
        self.assertIsNotNone(refs)
        self.assertEqual(len(refs), 3)
        self.assertIn("佐藤一郎", refs[0])

    def test_bracket_numbering(self):
        text = "本文\n参考文献\n[1] A B C についての研究, 2010.\n[2] D E F に関する検討, 2011."
        refs = extract_references(text)
        self.assertEqual(len(refs), 2)

    def test_fullwidth_numbering(self):
        text = "本文\n参考文献\n１）全角番号の文献その一に関する研究, 2012.\n２）全角番号の文献その二の検討, 2013."
        refs = extract_references(text)
        self.assertEqual(len(refs), 2)

    def test_doboku_numbering(self):
        # 土木学会式「文1)」
        text = "本文\n参考文献\n文1) 土木学会式の文献に関する研究, 2014.\n文2) 二件目の文献の検討, 2015."
        refs = extract_references(text)
        self.assertEqual(len(refs), 2)

    def test_multiline_entry_merged(self):
        """跨行条目应合并为一条。"""
        text = (
            "本文\n参考文献\n"
            "1) 非常に長い著者名の一覧と長い論文タイトルがここにあって\n"
            "   一行に収まらず次の行へ折り返している, 構造工学論文集, 2018.\n"
            "2) 二件目の文献に関する検討, 2019."
        )
        refs = extract_references(text)
        self.assertEqual(len(refs), 2)
        self.assertIn("折り返している", refs[0])

    def test_end_section_truncated(self):
        """参考文献の後ろの謝辞は取り込まない。"""
        text = (
            "本文\n参考文献\n"
            "1) 文献その一に関する研究, 2018.\n"
            "2) 文献その二の検討, 2019.\n"
            "謝辞\n本研究は科研費の助成を受けたものである。"
        )
        refs = extract_references(text)
        self.assertEqual(len(refs), 2)
        self.assertFalse(any("科研費" in r for r in refs))

    def test_takes_last_header(self):
        """序論で「参考文献」に言及していても、最後の章節見出しを起点にする。"""
        text = (
            "1. 序論\n既往の参考文献\n"  # ← 紛らわしいが見出しではない長さ
            + _body(40)
            + "\n参考文献\n1) 真の参考文献その一, 2020.\n2) 真の参考文献その二, 2021."
        )
        refs = extract_references(text)
        self.assertIsNotNone(refs)
        self.assertEqual(len(refs), 2)
        self.assertIn("真の参考文献その一", refs[0])

    def test_no_references_returns_none(self):
        text = _body(30) + "\n5. 結論\n本研究の成果をまとめた。"
        self.assertIsNone(extract_references(text))

    def test_empty_returns_none(self):
        self.assertIsNone(extract_references(""))
        self.assertIsNone(extract_references("   \n  \n"))

    def test_paragraph_entry_docx(self):
        paragraphs = [
            "緒言",
            "本研究の背景を述べる。",
            "参考文献",
            "1) docx 形式の文献その一, 2016.",
            "2) docx 形式の文献その二, 2017.",
        ]
        refs = extract_references_from_paragraphs(paragraphs)
        self.assertEqual(len(refs), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
