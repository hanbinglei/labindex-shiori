"""M14：隔离复现单篇修正、旧库浏览、坏数据与文件换稿。"""
from contextlib import closing
import sqlite3
import unittest
from unittest.mock import patch

from src.indexer.engine import IndexerEngine
from src.web import app as web
from test_overlay_workflow import OverlayFixture


class PublicationTests(OverlayFixture):
    def test_json_shape_failure_is_local(self):
        with self.db:
            self.db.execute("""UPDATE auto_metadata SET extra_metadata='[]',
                               authors='["A", 1]', keywords='["steel", null]' WHERE file_id=1""")
        self.db.row_factory = sqlite3.Row
        docs = IndexerEngine(self.cfg)._build_documents(self.db)
        self.assertEqual(len(docs), 3)
        self.assertEqual((docs[0]["authors"], docs[0]["keywords"]), ("A", "steel"))
        self.assertNotIn("note", docs[0])
        with self.db:
            self.db.execute("""UPDATE auto_metadata SET authors='{}', keywords='123' WHERE file_id=1""")
        detail = self.http.get("/api/document/1").json
        self.assertEqual((detail["authors"], detail["keywords"]), ([], []))
        self.assertEqual(self.http.get("/api/quality").json["documents"][0]["issues"]["parse"], "invalid")

    def test_legacy_reads_do_not_write(self):
        with self.db:
            self.db.execute("UPDATE auto_metadata SET researcher='A',academic_year=2021")
            self.db.execute("INSERT INTO auto_relations(source_file_id,target_file_id,relation_type,detail)"
                            " VALUES(1,2,'citation','{}')")
        snapshot = self.db.execute("PRAGMA data_version").fetchone()
        for url in ("stats", "relations/1", "lineage", "researcher/A", "document/1", "stats"):
            with self.subTest(url=url):
                self.assertEqual(self.http.get("/api/" + url).status_code, 200)
                self.assertEqual(self.db.execute("PRAGMA data_version").fetchone(), snapshot)
        self.assertEqual(self.db.execute("SELECT detail FROM auto_relations").fetchone()[0], "{}")

    def test_upgrade_is_explicit_repeatable_and_atomic(self):
        from src.relation import upgrade
        with self.db:
            self.db.execute("UPDATE library_state SET relation_rules='legacy'")
            self.db.execute("INSERT INTO auto_relations(source_file_id,target_file_id,relation_type,detail)"
                            " VALUES(1,2,'citation','{}')")
        version = self.db.execute("PRAGMA data_version").fetchone()
        first = upgrade.preview(self.cfg)
        self.assertEqual(self.db.execute("PRAGMA data_version").fetchone(), version)
        self.assertTrue(self.http.get("/api/config").json["relation_upgrade"])
        self.assertEqual(self.post("correct", file_id=1, field="year", value="2007").status_code, 409)
        self.assertEqual(self.db.execute("SELECT count(*) FROM overlay_corrections").fetchone()[0], 0)
        with self.assertRaises(ValueError):
            upgrade.apply(self.cfg, "outdated-token")
        self.assertTrue(self.http.get("/api/config").json["relation_upgrade"])
        result, backup = upgrade.apply(self.cfg, first["token"])
        with closing(sqlite3.connect(backup)) as saved:
            self.assertEqual(saved.execute("SELECT detail FROM auto_relations").fetchone()[0], "{}")
        self.assertEqual(first, result)
        again = upgrade.preview(self.cfg)
        self.assertEqual([again[k] for k in ("added","removed","changed")], [0,0,0])
        self.assertFalse(self.http.get("/api/config").json["relation_upgrade"])


class RevisionTests(unittest.TestCase):
    def test_changed_identity_failure_undo_and_restore(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from src.config import AppConfig
        from src.database.schema import init_database
        from src.scanner.engine import ScannerEngine
        from src.parser.engine import ParserEngine
        from src.overlay.manager import OverlayManager
        from docx import Document
        base = Path(self.enterContext(TemporaryDirectory()))
        root = base / "samples"
        root.mkdir()
        path = root / "thesis.docx"
        cfg = AppConfig({"SCAN_ROOTS": [str(root)], "scanner": {
            "stable_threshold_sec": 0, "supported_extensions": [".docx"]}}, base)
        init_database(cfg.database.path)
        db = self.enterContext(closing(sqlite3.connect(cfg.database.path)))
        self.enterContext(patch.object(web, "_get_config", return_value=cfg))
        http = web.app.test_client()
        def version(title):
            doc = Document()
            doc.core_properties.title = title
            doc.add_paragraph(title)
            doc.save(path)
            ScannerEngine(cfg).scan_full()
            self.assertEqual(ParserEngine(cfg).parse_pending()["parsed"], 1)
        def review(fid, flag):
            return http.post("/api/revisions/review", json={"id":fid,"prior_id":1,"reviewed":flag})
        version("Alpha Steel Beams")
        saved = path.read_bytes()
        manager = OverlayManager(cfg)
        manager.correct(1, "title", "Verified Alpha")
        manager.exclude(1)
        version("Beta Concrete Slabs")
        self.assertEqual(http.get("/api/document/1").status_code, 404)
        current = http.get("/api/document/2").json
        self.assertEqual(current["title"], "Beta Concrete Slabs")
        self.assertFalse(current["excluded"])
        self.assertEqual(current["last_success"]["hash"],current["versions"][0]["current_hash"])
        self.assertEqual(current["versions"][0]["corrections"]["title"], "Verified Alpha")
        self.assertTrue(current["versions"][0]["excluded"])
        self.assertEqual(review(2, True).status_code, 200)
        self.assertTrue(http.get("/api/quality").json["revisions"][0]["reviewed"])
        self.assertEqual(review(2, False).status_code, 200)
        self.assertFalse(http.get("/api/quality").json["revisions"][0]["reviewed"])
        path.write_bytes(b"damaged synthetic version")
        ScannerEngine(cfg).scan_full()
        self.assertEqual(ParserEngine(cfg).parse_pending()["errors"], 1)
        invalid = http.get("/api/document/3").json
        self.assertIsNone(invalid["title"])
        self.assertTrue(invalid["parse_pending"])
        self.assertIsNone(invalid["last_success"])
        self.assertEqual(review(2, True).status_code, 409)
        path.write_bytes(saved)
        ScannerEngine(cfg).scan_full()
        self.assertEqual(ParserEngine(cfg).parse_pending()["parsed"], 1)
        restored = http.get("/api/document/1").json
        self.assertEqual(restored["title"], "Verified Alpha")
        self.assertTrue(restored["excluded"])
        self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(path.read_bytes(), saved)
