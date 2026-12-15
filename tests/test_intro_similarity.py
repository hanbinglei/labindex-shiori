"""共享序论按文件数计入 IDF，文件对仍按自身研究者和已有证据筛选。"""

from contextlib import redirect_stdout
from io import StringIO
import math
import json
import sqlite3
from contextlib import closing
from src.database.schema import SCHEMA_DDL
from pathlib import Path
import unittest
from unittest.mock import patch

from src.config import AppConfig
from src.relation.engine import RelationEngine


class IntroSimilarityTests(unittest.TestCase):
    def test_shared_text_weights_and_per_file_edges(self):
        config = AppConfig({}, Path("."))
        config.relation.intro_n_gram_range = (1, 1)
        config.relation.intro_min_chars = 1
        engine = RelationEngine(config)
        docs = [
            {"id": i, "researcher": person, "academic_year": 2020, "abstract": abstract}
            for i, (person, abstract) in enumerate([
                ("甲", "甲甲乙"), ("乙", "乙丙"), ("甲", "甲"), ("丙", "甲甲乙"), ("丁", "丁"),
            ], start=1)
        ]
        # 甲组两篇共用较长文本。加上丙组，共三篇使用“甲甲乙”。
        idf = lambda count: 1 + math.log(5 / (1 + count))
        a, b, c = idf(3), idf(4), idf(1)
        score = b**2 / (math.sqrt(4*a**2 + b**2) * math.sqrt(b**2 + c**2))
        for threshold in (0.0, 0.1, 0.9):
            with self.subTest(threshold=threshold):
                config.relation.intro_similarity_threshold = threshold
                with closing(sqlite3.connect(":memory:")) as db, redirect_stdout(StringIO()):
                    db.executescript(SCHEMA_DDL)
                    engine._conn = db
                    with patch.object(engine, "_get_existing_definitive_pairs", return_value={(1, 2)}):
                        engine._calc_intro_similarity(docs)
                    edges = {(a,b): json.loads(raw) for a,b,raw in db.execute(
                        "SELECT source_file_id,target_file_id,detail FROM expanded_relations")}
                    self.assertEqual(len(edges), engine._stats["intro_similarity"])
                    self.assertLessEqual(db.execute("SELECT count(*) FROM intro_matches").fetchone()[0], len(edges))
                scores = {(1, 4): 1.0, (3, 4): 1.0, (2, 3): score, (2, 4): score,
                          (1, 5): 0, (2, 5): 0, (3, 5): 0, (4, 5): 0}
                expected = {key: round(value, 4) for key, value in scores.items() if value >= threshold}
                self.assertEqual({key: value["cosine_sim"] for key, value in edges.items()}, expected)
                if (2, 3) in edges:
                    detail = edges[2, 3]
                    self.assertEqual(detail["top_grams"], ["乙"])
                    self.assertEqual((detail["text1_preview"], detail["text2_preview"]), ("乙丙", "甲甲乙"))

    def test_confirmed_comparison_survives_rebuild_without_duplicate(self):
        cfg = AppConfig({}, Path("."))
        cfg.relation.intro_min_chars = 1
        cfg.relation.intro_similarity_threshold = 0
        engine = RelationEngine(cfg, quiet=True)
        docs = [dict(id=i, researcher=str(i), academic_year=2023, abstract="共通測定")
                for i in (1, 2, 3)]
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript(SCHEMA_DDL)
            engine._conn = db
            engine._calc_intro_similarity(docs)
            db.execute("""INSERT INTO overlay_relation_actions(source_file_id,target_file_id,relation_type,action)
                          VALUES(1,2,'intro_similarity','confirm')""")
            saved = db.execute("SELECT detail FROM intro_pairs WHERE target_file_id=2").fetchone()[0]
            engine._clear_recomputable()
            docs[0]["abstract"] = "変更済み"
            engine._calc_intro_similarity(docs)
            self.assertEqual(db.execute("SELECT detail FROM expanded_relations WHERE target_file_id=2").fetchall(),
                             [(saved,)])
            self.assertEqual(db.execute("SELECT count(*) FROM expanded_relations").fetchone()[0], 3)
