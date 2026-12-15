"""通过隔离旧库、真实路由和重算验证逐条引用确认。"""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from src.config import AppConfig
from src.database.schema import init_database
from src.relation.engine import RelationEngine
from src.web import app as web


class CitationChoiceTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.cfg = AppConfig({}, Path(tmp))
        init_database(self.cfg.database.path)
        self.engine = RelationEngine(self.cfg)
        self.enterContext(patch.object(web, "_get_config", return_value=self.cfg))
        self.enterContext(patch.object(web, "_load_manual_edges", return_value=[]))
        self.http = web.app.test_client()
        self.title = "A distinctive complete paper title"
        self.ref = "X" * 205 + " " + self.title
        self.refs = [self.ref + " 甲", self.ref + " 乙", self.ref + " 乙"]
        with closing(sqlite3.connect(self.cfg.database.path)) as db, db:
            for fid, title in [(1, self.title), (2, self.title + " 甲"), (3, self.title), (8, "引用方ファイル")]:
                db.execute("INSERT INTO auto_files(id,filename,path,extension) VALUES (?,'paper.pdf',?,'.pdf')",
                           (fid, str(fid) + "/paper.pdf"))
                db.execute("INSERT INTO auto_metadata(file_id,title,academic_year,researcher,references_text)"
                           " VALUES (?,?,2020,?,?)", (fid, title, str(fid), json.dumps(self.refs if fid == 8 else [])))
            db.execute("INSERT INTO auto_relations(source_file_id,target_file_id,relation_type,confidence,detail)"
                       " VALUES (1,8,'citation','确定',?)", (json.dumps({"citation_edges": [
                           {"citing_file_id": 8, "cited_file_id": 1, "matched_ref": self.ref[:200]}]}),))
            db.execute("INSERT INTO overlay_relation_actions(source_file_id,target_file_id,relation_type,action)"
                       " VALUES (1,8,'citation','confirm')")

    def rows(self, fid=8):
        return [r for r in self.http.get(f"/api/relations/{fid}").get_json() if r["relation_type"] == "citation"]

    def choose(self, key, target):
        return self.http.post("/api/overlay/citation-choice", json={
            "entry_key": key, "target_file_id": target, "citing_file_id": 8,
        }).status_code

    def check_projection(self, directed):
        edges = self.http.get("/api/lineage").get_json()["researcher_edges"]
        actual = {int(e["target_researcher"]) for e in edges if e["relation_type"] == "citation"
                  and e["direction"] == "cites" and e["source_researcher"] == "8"}
        self.assertEqual(actual, directed)
        profile = self.http.get("/api/researcher/8").get_json()["lineage"]
        self.assertEqual({int(r["researcher"]) for r in profile["predecessors"]
                          if any(e["type"] == "citation" for e in r["relations"])}, directed)

    def recalculate(self):
        with redirect_stdout(StringIO()):
            self.engine.calculate_all()

    def test_legacy_first_open_independent_choices_reorder_and_undo(self):
        self.check_projection(set())
        rows = self.rows()
        self.assertEqual(len(rows), 7)
        self.assertTrue(all((r["direction"], r["confidence"], r["citing_file_id"], r["cited_file_id"])
                            == ("unknown", "候选", None, None) for r in rows))
        entries = {r["citation_entry"]["reference_number"]: r["citation_entry"] for r in rows}
        first, second, third = [entries[i]["entry_key"] for i in (1, 2, 3)]
        self.assertNotEqual(second, third)
        self.assertEqual(entries[1]["matched_ref"], self.refs[0])
        self.assertEqual([c["id"] for c in entries[1]["candidates"]], [1, 2, 3])
        self.assertEqual(self.choose(second, 2), 409)
        self.assertEqual(self.choose(first, 2), 200)
        self.assertEqual(self.choose(second, 1), 200)
        self.check_projection({1, 2})
        with closing(sqlite3.connect(self.cfg.database.path)) as db, db:
            refs = [self.refs[1], self.refs[0], self.refs[2]]
            db.execute("UPDATE auto_metadata SET references_text=? WHERE file_id=8", (json.dumps(refs),))
        self.recalculate()
        self.assertEqual([(r["direction"], r["id"]) for r in self.rows(2)], [("cited_by", 8)])
        self.check_projection({1, 2})
        self.assertEqual(self.choose(first, 3), 200)
        self.check_projection({1, 3})
        self.assertEqual(self.choose(first, None), 200)
        self.check_projection({1})
        self.assertEqual(self.choose(second, None), 200)
        self.recalculate()
        self.check_projection(set())

    def replace_data(self, title, refs):
        with closing(sqlite3.connect(self.cfg.database.path)) as db, db:
            db.execute("UPDATE auto_metadata SET title=? WHERE file_id=1", (title,))
            db.execute("UPDATE auto_metadata SET references_text=?,ref_count=? WHERE file_id=8",
                       (json.dumps(refs), len(refs)))

    def test_legacy_excludes_publisher_and_body_preserves_raw_text(self):
        title = "Architectural Institute of Japan"
        refs = [title + " (1997) Recommendations for steel frames",
                "2.1.2　接合部の実験計画 " + self.title,
                "1) Test study, 2020 謝辞 " + self.title]
        self.replace_data(title, refs)
        with closing(sqlite3.connect(self.cfg.database.path)) as db, db:
            db.execute("UPDATE auto_relations SET detail=?", (json.dumps({"entry_version": 1}),))
        self.assertEqual(self.rows(), [])
        self.recalculate()
        self.assertEqual(self.rows(), [])
        entries = self.http.get("/api/document/8").json["references"]
        self.assertEqual([row["text"] for row in entries], refs)
        self.assertEqual(entries[1]["evidence"], "")
        self.assertEqual(entries[2]["evidence"], "1) Test study, 2020")
        self.assertEqual(self.http.get("/api/reference-review").json[0]["issues"], 2)

    def test_fragment_and_wrapped_require_explicit_choice_even_when_unique(self):
        for target, ref, reason in (
            ("Guidelines for Design", "Guidelines for Design of Steel Beams", "fragment"),
            ("特殊高強度ボルトを用いた鋼管柱の", "特殊高強度ボルトを用いた鋼管柱の曲げ耐力", "fragment"),
            ("鋼管柱の曲げ耐力に関する研究", "鋼管柱の曲げ 耐力に関する研究", "wrapped"),
        ):
            with self.subTest(target=target):
                self.replace_data(target, [ref])
                self.recalculate()
                row, = self.rows()
                self.assertEqual((row["direction"], row["confidence"]), ("unknown", "候选"))
                entry = row["citation_entry"]
                self.assertEqual(entry["match_kind"], reason)
                self.assertEqual(self.choose(entry["entry_key"], 1), 200)
                self.recalculate()
                self.assertEqual(self.rows()[0]["cited_file_id"], 1)
                self.assertEqual(self.choose(entry["entry_key"], None), 200)
                self.assertEqual(self.rows()[0]["direction"], "unknown")

    def test_existing_user_selection_survives_automatic_noise_filter(self):
        import hashlib
        title = "Architectural Institute of Japan"
        self.replace_data(title, [title])
        self.recalculate()
        self.assertEqual(self.rows(), [])
        key = hashlib.sha256(title.encode()).hexdigest() + ".1"
        self.assertEqual(self.choose(key, 1), 409)
        with closing(sqlite3.connect(self.cfg.database.path)) as db, db:
            db.execute("INSERT INTO overlay_citation_choices VALUES(8,?,1)", (key,))
        self.recalculate()
        self.assertEqual(self.rows()[0]["citation_entry"]["status"], "confirmed")
        self.assertEqual(self.choose(key, None), 200)
        self.assertFalse(self.rows())

    def test_rejects_stale_or_hidden_selection(self):
        entry = self.rows()[0]["citation_entry"]
        key = entry["entry_key"]
        with closing(sqlite3.connect(self.cfg.database.path)) as db, db:
            db.execute("INSERT INTO overlay_exclusions(file_id) VALUES (1)")
            db.execute("UPDATE auto_files SET status='deleted' WHERE id=3")
        for fid in (1, 3, 8, 999):
            self.assertEqual(self.choose(key, fid), 409)
        self.assertEqual(self.choose(key, True), 400)
        self.assertEqual(self.choose("missing", None), 409)
        self.assertFalse(self.rows(1))
        self.assertFalse(self.rows(3))
        for row in self.rows():
            self.assertTrue(all(c["id"] == 2 for c in row["citation_entry"]["candidates"]))
