"""
text_cleaning 单元测试（不依赖 DB / NAS）。

覆盖 intro_similarity 噪声治理（M13）的核心：从序论文本剔除数据库水印、
网站导航、出版社页脚，并正确判定「有意义的日文序论」。

运行：python tests/test_text_cleaning.py
"""

import os
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from src.parser.text_cleaning import clean_intro_text, is_meaningful_intro  # noqa: E402


class TestCleanIntroText(unittest.TestCase):
    def test_removes_db_watermark(self):
        s = "Architectural Institute of Japan NII-Electronic Library Service Architectural Institute of Japan"
        self.assertFalse(is_meaningful_intro(s))
        self.assertNotIn("Architectural Institute", clean_intro_text(s))

    def test_removes_site_navigation(self):
        s = "RECENTLY ADDED ADVANCED SEARCH New Search Last Search Search History Search Help RSS FEEDS SUBMIT"
        self.assertFalse(is_meaningful_intro(s))

    def test_removes_price_footer(self):
        s = "※価格は全て税込みです。 8,000円 情報交流正会員価格: 7,200円 10％引 第1版 第3刷 1.04kg 376ページ ISBNコード： 978-4-88910-123-2"
        self.assertFalse(is_meaningful_intro(s))
        cleaned = clean_intro_text(s)
        self.assertNotIn("税込", cleaned)
        self.assertNotIn("ISBN", cleaned)

    def test_keeps_real_intro(self):
        s = ("本研究では，CFT 柱の耐震性能に関する実験的検討を行う．"
             "部材断面の寸法効果や充填材の影響について，繰り返し載荷実験により評価する．")
        self.assertTrue(is_meaningful_intro(s))
        self.assertIn("CFT", clean_intro_text(s))
        self.assertIn("耐震性能", clean_intro_text(s))

    def test_real_intro_with_watermark_prefix(self):
        # 真序论前面粘了水印：清洗后仍应保留为有意义
        s = ("Architectural Institute of Japan NII-Electronic Library Service "
             "本研究は鋼構造接合部の力学挙動を有限要素解析により明らかにすることを目的とする．")
        self.assertTrue(is_meaningful_intro(s))
        self.assertNotIn("NII-Electronic", clean_intro_text(s))
        self.assertIn("接合部", clean_intro_text(s))

    def test_empty_and_none(self):
        self.assertEqual(clean_intro_text(""), "")
        self.assertEqual(clean_intro_text(None), "")
        self.assertFalse(is_meaningful_intro(""))
        self.assertFalse(is_meaningful_intro(None))

    def test_pure_english_not_meaningful(self):
        # 纯英文（无日文实质内容）不算有效日文序论
        self.assertFalse(is_meaningful_intro("This paper presents a study on steel structures."))


if __name__ == "__main__":
    unittest.main(verbosity=2)
