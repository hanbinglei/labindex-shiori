"""通过公开读写接口验证方向；所有数据库和文档记录均为临时合成数据。"""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path

from src.config import AppConfig
from src.database.schema import init_database
from src.overlay.manager import OverlayManager
from src.relation.engine import RelationEngine


class RelationDirectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = AppConfig({}, Path(tmp.name))
        self.path = self.config.database.path
        init_database(self.path)
        self.engine = RelationEngine(self.config)
        self.manager = OverlayManager(self.config)
        self.titles = {2: "Temperature driven response", 9: "Measured concrete cracking"}
        # 特意安排高 ID、早年份的文档引用低 ID、晚年份的文档。
        with closing(sqlite3.connect(self.path)) as db, db:
            for fid, title in self.titles.items():
                db.execute("INSERT INTO auto_files(id,path,filename,extension) VALUES (?,?,?,'.pdf')",
                           (fid, title, title))
                db.execute("INSERT INTO auto_metadata(file_id,title,academic_year,researcher) VALUES (?,?,?,?)",
                           (fid, title, 2022 if fid == 2 else 2010, str(fid)))

    def execute(self, sql, args=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(sql, args).fetchall()

    def refs(self, fid, *targets):
        self.execute("UPDATE auto_metadata SET references_text=? WHERE file_id=?",
                     (json.dumps([self.titles[t] for t in targets]), fid))

    def recalculate(self):
        with redirect_stdout(StringIO()):
            return self.engine.calculate_all()

    def citations(self, fid):
        return [r for r in self.engine.get_relations_for_doc(fid) if r["direction"] is not None]

    def test_reverse_id_and_year(self):
        self.refs(9, 2, 2)
        self.assertEqual(self.recalculate()["citation"], 1)
        for fid, expected in [(2, "cited_by"), (9, "cites")]:
            row, = self.citations(fid)
            self.assertEqual((row["direction"], row["citing_file_id"], row["cited_file_id"]),
                             (expected, 9, 2))
            self.assertEqual(row["detail"]["matched_ref"], self.titles[2])
        profile = self.engine.get_researcher_profile("9")["lineage"]
        self.assertEqual(profile["predecessors"][0]["researcher"], "2")
        self.assertEqual(profile["successors"], [])

    def test_mutual_citations_and_pair_level_reject(self):
        self.refs(2, 9)
        self.refs(9, 2)
        for _ in range(2):
            self.assertEqual(self.recalculate()["citation"], 2)
            rows = self.citations(2)
            self.assertCountEqual([r["direction"] for r in rows], ["cites", "cited_by"])
            edges = [r for r in self.engine.get_all_relations() if r["relation_type"] == "citation"]
            self.assertEqual(len({r["id"] for r in edges}), 1)
            self.assertCountEqual([(r["citing_file_id"], r["cited_file_id"]) for r in edges],
                                  [(2, 9), (9, 2)])
        self.execute("INSERT INTO overlay_relation_actions(source_file_id,target_file_id,relation_type,action)"
                     " VALUES (2,9,'citation','reject')")
        self.assertEqual(self.citations(2), [])
        self.assertFalse(any(r["direction"] for r in self.engine.get_all_relations()))

    def test_unmigrated_confirmed_legacy_row_recovers_from_refs(self):
        self.execute("ALTER TABLE overlay_relations DROP COLUMN citing_file_id")
        self.execute("INSERT INTO auto_relations(id,source_file_id,target_file_id,relation_type,detail)"
                     " VALUES (42,2,9,'citation',?)", (json.dumps({"matched_ref": self.titles[2]}),))
        self.execute("INSERT INTO overlay_relation_actions(source_file_id,target_file_id,relation_type,action)"
                     " VALUES (2,9,'citation','confirm')")
        row, = self.citations(9)
        self.assertEqual((row["direction"], row["citing_file_id"], row["cited_file_id"]),
                         ("unknown", None, None))
        profile = self.engine.get_researcher_profile("9")["lineage"]
        self.assertEqual(profile["unknown"][0]["researcher"], "2")
        self.assertEqual((profile["predecessors"], profile["successors"]), ([], []))
        self.refs(9, 2)
        self.recalculate()
        row, = self.citations(9)
        self.assertEqual(row["direction"], "cites")
        self.assertEqual(self.execute("SELECT id FROM auto_relations WHERE relation_type='citation'"), [(42,)])

    def test_manual_both_directions_and_query_viewpoint(self):
        for kind in ("cites", "cited_by", "related"):
            self.assertEqual(self.manager.add_relation(9, 2, kind, kind)["status"], "ok")
        self.assertEqual(self.manager.add_relation(2, 9, "cited_by")["status"], "error")
        for fid, expected in [(9, ["cites", "cited_by", None]), (2, ["cited_by", "cites", None])]:
            rows = self.manager.show(fid)["relations"]
            self.assertEqual([r["direction"] for r in rows], expected)
            self.assertEqual([r["type"] for r in rows], [expected[0], expected[1], "related"])
            rows = sorted(self.citations(fid), key=lambda r: r["detail"], reverse=True)
            self.assertEqual([r["direction"] for r in rows], expected[:2])
        self.assertEqual(self.engine.get_all_relations(), [])
        rows = self.engine.get_all_relations(include_overlay=True)
        self.assertCountEqual([(r["citing_file_id"], r["cited_file_id"]) for r in rows],
                              [(9, 2), (2, 9), (None, None)])

    def test_old_manual_direction_stays_unknown_after_migration_and_recompute(self):
        self.execute("ALTER TABLE overlay_relations DROP COLUMN citing_file_id")
        self.execute("INSERT INTO overlay_relations(file_id_a,file_id_b,relation_type,note)"
                     " VALUES (2,9,'cites','old')")
        for stage in ("unmigrated", "migrated", "recalculated"):
            if stage == "migrated":
                self.assertEqual(self.manager.add_relation(9, 2, "related")["status"], "ok")
                init_database(self.path)
            if stage == "recalculated":
                self.refs(9, 2)
                self.recalculate()
            row, = [r for r in self.citations(2) if r["source"] == "overlay"]
            self.assertEqual((row["direction"], row["relation_type"], row["detail"]),
                             ("unknown", "citation", "old"))
            self.assertIsNone(self.manager.show(9)["relations"][0]["citing_file_id"])
