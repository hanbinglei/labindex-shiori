"""用合成封面、独立 SQLite 验证文档年份与题名。"""

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from src.config import AppConfig
from src.database.schema import init_database
from src.overlay.manager import OverlayManager
from src.parser.engine import ParserEngine
from src.parser.front_matter import extract_title, extract_year
from src.scanner.engine import ScannerEngine
from src.web import app as web


class FrontMatterTests(unittest.TestCase):
    def test_date_evidence(self):
        for text, year in [
            ("発表日：令和元年５月１日", 2019), ("平成３１年４月３０日", 2019),
            ("昭和64年1月7日", 1989), ("平成元年1月8日", 1989),
            ("(2013.3.19)", 2013), ("２０２０／０２／２９", 2020),
            ("提出年月日： 令和 ６ 年 ３ 月 １ 日", 2024), ("2021-02", 2021),
            ("March 2020", 2020), ("Published: Feb. 29, 2024", 2024), ("Year: 2018", 2018),
        ]:
            with self.subTest(text=text):
                self.assertEqual(extract_year(text), (year, text))

    def test_conflicts_and_invalid_dates(self):
        for text in ("平成31年5月", "令和元年4月", "昭和64年1月8日", "平成元年1月7日",
                     "2021/2/29", "2024.13", "February 30, 2024", "2024年0月", "令和0年",
                     "2023年3月\n2024年3月", "出版年: 2023\n発表年: 2024"):
            with self.subTest(text=text):
                self.assertEqual(extract_year(text), (None, None))
        self.assertEqual(extract_year("2010年3月\n提出日：2024年3月"), (2024, "提出日：2024年3月"))

    def test_other_numbers_and_sections_do_not_supply_dates(self):
        for text in ("2023 年度 卒業論文", "令和5年度", "2023", "2019年度の調査",
                     "平成28年熊本地震による被害", "2020年に実施した実験", "A20151234", "2019–2020",
                     "参考文献\n2022.03", "References\n2019/10/05", "1. はじめに\n2019年3月",
                     "第２章 解析\n2016年", "要旨\n2016年", "目次\n2024年"):
            with self.subTest(text=text):
                self.assertEqual(extract_year(text), (None, None))

    def test_title_continuations_and_noise(self):
        body = "鋼管柱を用いた\n接合部における\n変形性能の検討"
        for prop in ("PowerPoint プレゼンテーション", "<4D6963726F736F6674>", "スライド 1",
                     "Microsoft Word - source.docx", "第2章 既往の研究について", "2020/02/13"):
            candidate = "令和５年度 修士論文\n日本建築学会大会学術講演梗概集\n" + body + "\n研究室"
            self.assertEqual(extract_title(candidate, prop), (body.replace("\n", ""), "inferred"))
        self.assertEqual(extract_title(body, "日本建築学会の活動史に関する研究"),
                         ("日本建築学会の活動史に関する研究", "annotated"))

    def test_academic_label_inside_real_title(self):
        for title in ("2019年度キャリブ試験", "Introduction to Steel Structures", "Year of Construction and Risk"):
            self.assertEqual(extract_title(title), (title, "inferred"))
            self.assertEqual(extract_year(title), (None, None))

    def test_do_not_join_names_or_body(self):
        for suffix in ("指導教員 田中 太郎", "建築構造研究室", "田中 太郎", "山田太郎", "第3章 実験方法",
                       "本研究では実験を行う。", "2023年3月", "参考文献\n解析手法の検討"):
            self.assertIsNone(extract_title("鋼管柱梁接合部の\n" + suffix)[0])
        self.assertIsNone(extract_title("4.1 本論文の結論\n結果をここにまとめる")[0])
        self.assertIsNone(extract_title("-4 -2 0 2 4 6 8 1012")[0])

    def test_three_formats_through_scanner_parser_and_detail(self):
        import fitz
        from docx import Document
        from pptx import Presentation

        tmp = self.enterContext(tempfile.TemporaryDirectory())
        base = Path(tmp)
        root = base / "files"
        root.mkdir()
        cfg = AppConfig({"database": {"path": "trial.db"}, "SCAN_ROOTS": [str(root)],
                         "scanner": {"supported_extensions": [".pdf", ".docx", ".pptx"],
                                     "stable_threshold_sec": 0}}, base)
        init_database(cfg.database.path)
        with fitz.open() as doc:
            doc.set_metadata({"title": "Architectural Institute of Japan"})
            doc.new_page().insert_text((40, 90), "Mechanical performance of steel joints\nMarch 2022")
            doc.new_page().insert_text((40, 90), "References\n1993.04\n1993.04\n1993.04")
            doc.save(root / "paper.pdf")
        word = Document()
        word.core_properties.title = "第1章 実験について"
        word.add_paragraph("令和４年度 修士論文")
        word.add_paragraph("鋼管柱の接合部における\n復元力特性の検討", style="Title")
        word.add_paragraph("提出日：令和５年３月")
        word.add_paragraph("参考文献\n1999\n1999")
        word.save(root / "paper.docx")
        ppt = Presentation()
        ppt.core_properties.title = "スライド 1"
        cover = ppt.slides.add_slide(ppt.slide_layouts[0])
        cover.shapes.title.text = "鋼管柱を用いた\v接合部の実験的研究"
        cover.placeholders[1].text = "2021年度"
        ppt.slides.add_slide(ppt.slide_layouts[0]).shapes.title.text = "2012年3月"
        ppt.save(root / "2021.pptx")
        ScannerEngine(cfg).scan_incremental()
        self.assertEqual(ParserEngine(cfg).parse_pending()["parsed"], 3)
        self.enterContext(patch.object(web, "_get_config", return_value=cfg))
        client = web.app.test_client()
        with closing(sqlite3.connect(cfg.database.path)) as conn:
            ids = dict(conn.execute("SELECT extension,id FROM auto_files"))

        def detail(ext):
            return client.get(f"/api/document/{ids[ext]}").json

        for ext, title, year, evidence in [
            (".pdf", "Mechanical performance of steel joints", 2022, "March 2022"),
            (".docx", "鋼管柱の接合部における復元力特性の検討", 2023, "提出日：令和５年３月"),
            (".pptx", "鋼管柱を用いた接合部の実験的研究", None, None),
        ]:
            info = detail(ext)
            self.assertEqual((info["title"], info["year"], info["year_evidence"]), (title, year, evidence))
        manager = OverlayManager(cfg)
        manager.correct(ids[".docx"], "year", "2024")
        manager.correct(ids[".docx"], "title", "Manual title")
        self.assertEqual(ParserEngine(cfg).parse_all()["parsed"], 3)
        info = detail(".docx")
        self.assertEqual((info["title"], info["year"], info["year_evidence"]),
                         ("Manual title", 2024, "提出日：令和５年３月"))
        manager.restore(ids[".docx"], "year")
        self.assertEqual(detail(".docx")["year"], 2023)
