"""用合成文档、独立端口与临时索引验证网页写入和故障恢复。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import meilisearch

from src.config import AppConfig, TopicConfig
from src.database.schema import init_database
from src.indexer.engine import IndexerEngine
from src.overlay.manager import OverlayManager
from src.relation.engine import RelationEngine
from src.web import app as web


class OverlayFixture(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg = AppConfig({}, self.root)
        self.cfg.meilisearch.api_key = "isolated-overlay-test-only"
        init_database(self.cfg.database.path)
        self.db = self.enterContext(closing(sqlite3.connect(self.cfg.database.path)))
        self.enterContext(patch.object(web, "_get_config", return_value=self.cfg))
        self.http = web.app.test_client()
        with self.db:
            for fid, title in enumerate(("Alphaquartz", "Betacobalt", "Betacobalt", "Deleted", "Hidden"), 1):
                self.db.execute("INSERT INTO auto_files(id,path,filename,extension,last_parsed) VALUES(?,?,?,'.pdf','parsed')",
                                (fid, f"folder{fid}/report.pdf", "report.pdf"))
                self.db.execute("INSERT INTO auto_metadata(file_id,title,title_source,keywords_source) VALUES(?,?,'inferred','annotated')",
                                (fid, title))
            self.db.execute("UPDATE auto_files SET status='deleted' WHERE id=4")
            self.db.execute("INSERT INTO overlay_exclusions(file_id) VALUES(5)")

    def post(self, action, **data):
        return self.http.post("/api/overlay/" + action, json=data)


class QualityTests(OverlayFixture):
    def snapshot(self):
        version = self.db.execute("PRAGMA data_version").fetchone()
        response = self.http.get("/api/quality")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.db.execute("PRAGMA data_version").fetchone(), version)
        return {item["id"]: item for item in response.json["documents"]}

    def test_groups_use_content_and_effective_titles(self):
        with self.db:
            self.db.execute("UPDATE auto_files SET file_size=123, hash=?", ("a"*64,))
            self.db.execute("UPDATE auto_files SET hash=? WHERE id=2", ("A"*64,))
            self.db.execute("UPDATE auto_files SET hash=? WHERE id=3", ("b"*64,))
            self.db.execute("UPDATE auto_metadata SET title='ＢＥＴＡcobalt ',doc_type='summary' WHERE file_id=2")
        self.assertEqual(self.http.get("/api/quality").json["total"], 3)
        docs = self.snapshot()
        self.assertEqual(set(docs), {1, 2, 3})
        self.assertEqual([d.get("identical") for d in docs.values()], [1, 1, None])
        self.assertEqual([d.get("versions") for d in docs.values()], [None, 2, 2])
        manager = OverlayManager(self.cfg)
        manager.correct(2, "title", "Alphaquartz")
        self.assertFalse(any("versions" in d for d in self.snapshot().values()))
        manager.restore(2, "title")
        manager.exclude(2)
        self.assertTrue(all(set(d["issues"]) == {"year"} for d in self.snapshot().values()))
        manager.include(2)
        self.assertEqual(self.snapshot(), docs)

    def test_unreliable_matches_and_incomplete_extraction(self):
        with self.db:
            self.db.execute("UPDATE auto_files SET file_size=0,hash=?", ("c"*64,))
            self.db.execute("UPDATE auto_metadata SET title='スライド１'")
            self.db.execute("INSERT INTO auto_files(id,path,filename,extension,file_size) VALUES(6,'p','p','.pdf',5)")
        docs = self.snapshot()
        self.assertEqual(docs[6]["issues"], {"parse": "pending"})
        self.assertFalse(docs[6]["has_metadata"])
        for i in (1, 2, 3):
            self.assertEqual(docs[i]["issues"], {"title": "placeholder", "parse": "empty_file",
                                                 "year": "missing_year"})
        with self.db:
            self.db.execute("UPDATE auto_files SET file_size=id")
            self.db.execute("UPDATE auto_files SET hash='unknown' WHERE id=3")
            self.db.execute("UPDATE auto_metadata SET extra_metadata='[',references_text='{}' WHERE file_id=1")
            self.db.execute("""UPDATE auto_metadata SET extra_metadata='{"partial_pdf":true}' WHERE file_id=2""")
            self.db.execute("""UPDATE auto_metadata SET extra_metadata='{"has_text_layer":false}' WHERE file_id=3""")
        docs = self.snapshot()
        self.assertFalse(any("identical" in d or "versions" in d for d in docs.values()))
        self.assertEqual([docs[i]["issues"]["parse"] for i in (1, 2, 3)], ["invalid", "partial", "no_text"])
        self.assertEqual(docs[1]["issues"]["references"], "invalid_refs")
        for endpoint in ("document/1", "stats"):
            self.assertEqual(self.http.get("/api/" + endpoint).status_code, 200)

    def test_correction_does_not_mask_legacy_parse_failure(self):
        with self.db:
            self.db.execute("UPDATE auto_metadata SET title=NULL,title_source=NULL,academic_year=2020 WHERE file_id=1")
        self.assertEqual(self.snapshot()[1]["issues"], {"parse": "pending", "title": "untitled", "year": "missing_year"})
        manager = OverlayManager(self.cfg)
        manager.correct(1, "year", "2021")
        manager.correct(1, "title", "New title")
        self.assertEqual(self.snapshot()[1]["issues"], {"parse": "pending"})
        manager.restore(1, "year")
        self.assertIn("year", self.snapshot()[1]["issues"])


class RelationIntegrityTests(OverlayFixture):
    def test_invalid_endpoints_and_old_orphans(self):
        mgr = OverlayManager(self.cfg)
        mgr._connect()
        try:
            self.assertEqual(mgr._conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            with self.assertRaises(sqlite3.IntegrityError):
                mgr._conn.execute("INSERT INTO overlay_relations(file_id_a,file_id_b) VALUES(1,99)")
        finally:
            mgr._close()
        with self.db:
            self.db.execute("ALTER TABLE overlay_relations DROP COLUMN citing_file_id")
            self.db.execute("INSERT INTO overlay_relations(file_id_a,file_id_b,relation_type) VALUES(1,99,'cites')")
            self.db.execute("INSERT INTO auto_files(id,path,filename,extension) VALUES(6,'unparsed','unparsed','.pdf')")
        for target in (True, "2", None, 1, 4, 5, 6, 99, 2**64):
            for a, b in ((1, target), (target, 1)):
                self.assertEqual(self.post("relation", file_id_a=a, file_id_b=b).status_code, 400)
        self.assertEqual(mgr.show(1)["relations"], [])
        self.assertEqual(RelationEngine(self.cfg).get_relations_for_doc(99), [])
        self.assertEqual(RelationEngine(self.cfg).get_all_relations(include_overlay=True), [])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM overlay_relations").fetchone()[0], 1)
        self.assertEqual(self.post("relation", file_id_a=2, file_id_b=1, type="cites").status_code, 200)
        self.assertEqual(self.post("relation", file_id_a=1, file_id_b=2, type="cited_by").status_code, 400)
        self.assertEqual(mgr.show(1)["relations"][0]["direction"], "cited_by")

    def test_unchanged_and_atomic_rollback(self):
        mgr = OverlayManager(self.cfg)
        self.assertTrue(mgr.correct(1, "title", "Alphaquartz")["unchanged"])
        with patch.object(RelationEngine, "_calc_citation", side_effect=RuntimeError("failure")):
            with self.assertRaises(RuntimeError):
                mgr.correct(1, "title", "Another")
        for table in ("overlay_corrections", "pending_index_sync"):
            self.assertEqual(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)

    def test_representatives_exclusion_and_effective_metadata(self):
        self.cfg.relation.intro_min_chars = 1
        self.cfg.relation.intro_similarity_enabled = True
        text = "構造実験と柱梁接合部の研究" * 12
        with self.db:
            for fid, person, kind, body in [(1, "甲", "thesis", "別" * 300),
                                           (2, "乙", "summary", text), (3, "甲", "summary", text)]:
                self.db.execute("UPDATE auto_metadata SET researcher=?,academic_year=2020,year=2018,"
                                "doc_type=?,abstract=?,keywords=? WHERE file_id=?",
                                (person, kind, body, '["steel"]', fid))
        manager = OverlayManager(self.cfg)
        engine = RelationEngine(self.cfg)
        engine.calculate_all()
        edges = [e for e in self.http.get("/api/lineage").json["researcher_edges"]
                 if e["relation_type"] == "intro_similarity"]
        self.assertEqual(len(edges), 1)
        self.assertEqual((edges[0]["strength"], edges[0]["file_pairs"]), (1, 2))
        self.assertEqual({f["id"] for f in edges[0]["evidence"][0]["files"]}, {2, 3})
        def kinds():
            return {r["relation_type"] for r in self.http.get("/api/relations/1").json}
        self.assertTrue({"keyword", "intro_similarity"} <= kinds())
        manager.exclude(3)
        self.assertNotIn("intro_similarity", kinds())
        manager.correct(1, "keywords", '["iron"]')
        self.assertNotIn("keyword", kinds())
        manager.correct(1, "year", "2021")
        self.assertEqual(engine.get_researcher_profile("甲")["documents"][0]["items"][0]["year"], 2021)
        self.assertEqual(self.http.get("/api/stats").json["total_docs"], 2)
        self.assertEqual(self.http.get("/api/stats").json["relations_total"], 0)
        manager.include(3)
        self.assertIn("intro_similarity", kinds())

    def test_bad_evidence_is_local_and_system_error_is_visible(self):
        with self.db:
            self.db.executemany("INSERT INTO auto_relations(source_file_id,target_file_id,relation_type,"
                                "confidence,detail) VALUES(1,?,'keyword','候选',?)", [(2, "{"), (3, "{}")])
        with self.assertLogs("src.relation.direction", level="WARNING"):
            rows = self.http.get("/api/relations/1").json
        self.assertEqual({r["id"]: r["evidence_error"] for r in rows}, {2: True, 3: False})
        with patch.object(RelationEngine, "get_relations_for_doc", side_effect=RuntimeError("failure")), \
                self.assertLogs(web.logger, level="ERROR"):
            self.assertEqual(self.http.get("/api/relations/1").status_code, 500)

    @unittest.skipUnless(os.name == "nt", "Windows 路径")
    def test_case_insensitive_open_and_neighbor_blocked(self):
        folder = self.root / "Papers"
        folder.mkdir()
        self.cfg.scan_roots = [str(folder).upper()]
        with patch("os.startfile") as launch:
            for parent, code in [(folder, 200), (self.root / "Papers2", 400)]:
                parent.mkdir(exist_ok=True)
                path = parent / "source.pdf"
                path.touch()
                with self.db:
                    self.db.execute("UPDATE auto_files SET path=? WHERE id=1", (str(path),))
                response = self.http.post("/api/open-file", json={"file_id": 1})
                self.assertEqual(response.status_code, code)
            launch.assert_called_once_with(str(folder / "source.pdf"))

    def test_picker_uses_current_titles_and_separate_paths(self):
        mgr = OverlayManager(self.cfg)
        rows = self.http.get("/api/overlay/relation-targets/1?q=beta").json
        self.assertEqual([r["id"] for r in rows], [2, 3])
        self.assertNotEqual(rows[0]["path"], rows[1]["path"])
        mgr.correct(2, "title", "次年度 50%")
        self.assertEqual([r["id"] for r in self.http.get("/api/overlay/relation-targets/1?q=%25").json], [2])
        for term in ("Deleted", "Hidden", "Alpha", ""):
            self.assertEqual(self.http.get("/api/overlay/relation-targets/1", query_string={"q": term}).json, [])


@unittest.skipUnless(os.environ.get("SHIORI_TEST_MEILI"), "需要独立 Meili 可执行文件")
class RealOverlayTests(OverlayFixture):
    def setUp(self):
        super().setUp()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.cfg.meilisearch.port = sock.getsockname()[1]
        self.client = meilisearch.Client(self.cfg.meilisearch.url, self.cfg.meilisearch.api_key, timeout=3)
        self.index = self.client.index(self.cfg.meilisearch.index_name)
        self.enterContext(patch.object(web, "_get_client", return_value=self.client))
        self.start_engine()

    def start_engine(self):
        log_path = self.root / "meili.log"
        log = self.enterContext(log_path.open("ab"))
        proc = subprocess.Popen([
            os.environ["SHIORI_TEST_MEILI"], "--http-addr", f"127.0.0.1:{self.cfg.meilisearch.port}",
            "--db-path", str(self.root / "meili"), "--no-analytics",
        ], cwd=self.root, env=dict(os.environ, MEILI_MASTER_KEY=self.cfg.meilisearch.api_key),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            stdout=log, stderr=log)
        self.proc = proc
        self.addCleanup(proc.wait, 15)
        self.addCleanup(proc.terminate)
        for _ in range(100):
            if proc.poll() is not None:
                break
            try:
                self.client.health()
                return
            except meilisearch.errors.MeilisearchCommunicationError:
                time.sleep(0.05)
        self.fail("独立 Meili 启动失败：" + log_path.read_text(encoding="utf-8", errors="replace")[-1500:])

    def hits(self, term):
        data = self.http.get("/api/search", query_string={"q": term}).json
        self.assertNotIn("error", data)
        return [r["id"] for r in data["hits"]]

    def test_rename_and_restore_refresh_search_and_citation_together(self):
        title = "A distinctive original paper containing evidence"
        with self.db:
            self.db.execute("UPDATE auto_metadata SET title=? WHERE file_id=1", (title,))
            self.db.execute("UPDATE auto_metadata SET references_text=? WHERE file_id=2", ('["' + title + '"]',))
        RelationEngine(self.cfg).calculate_all()
        def citations():
            return [r["cited_file_id"] for r in self.http.get("/api/relations/2").json
                    if r["relation_type"] == "citation"]
        self.assertEqual(citations(), [1])
        self.assertEqual(self.post("correct", file_id=1, field="title", value="Neontitanium").status_code, 200)
        self.assertEqual(self.hits("Neontitanium"), [1])
        self.assertEqual(citations(), [])
        self.assertEqual(self.post("restore", file_id=1, field="title").status_code, 200)
        self.assertEqual(self.hits("Neontitanium"), [])
        self.assertEqual(self.hits("distinctive"), [1])
        self.assertEqual(citations(), [1])

    def test_related_search_respects_manifest(self):
        engine = IndexerEngine(self.cfg)
        engine.index_all()
        def related(q):
            return self.http.get("/api/search", query_string=dict(mode="related", q=q)).json
        self.assertEqual(related("Betacobalt")["hits"], [])
        status = self.http.get("/api/index-status").json
        self.assertEqual((status["status"],status["visible"]),("ready",3))
        response = related("Betacobalx")
        self.assertFalse(response["offline"])
        self.assertEqual({x["id"] for x in response["hits"]}, {2, 3})
        with self.db:
            self.db.execute("UPDATE library_state SET library_id='other'")
            self.db.execute("INSERT INTO pending_index_sync VALUES(1)")
        self.assertTrue(related("Betacobalx")["offline"])
        self.assertEqual(self.http.get("/api/index-status").json["status"],"foreign")
        with self.assertRaises(RuntimeError):
            engine.sync_file(1)

    def test_missing_and_wrong_ids_do_not_leave_a_partial_index(self):
        engine = IndexerEngine(self.cfg)
        self.assertEqual(self.post("correct", file_id=1, field="year", value="2021").status_code, 200)
        self.assertCountEqual(self.hits(""), [1, 2, 3])
        engine._wait(self.client, self.index.delete_document(2))
        engine._wait(self.client, self.index.add_documents([{"id": 900, "title": "old"}]))
        self.assertEqual(self.index.get_stats().number_of_documents, 3)
        self.assertEqual(self.post("correct", file_id=1, field="year", value="2022").status_code, 200)
        self.assertCountEqual(self.hits(""), [1, 2, 3])
        self.assertEqual(self.db.execute("SELECT count(*) FROM pending_index_sync").fetchone()[0], 0)
        engine._wait(self.client, self.client.delete_index(self.index.uid))
        self.assertEqual(self.post("exclude", file_id=1).status_code, 200)
        self.assertCountEqual(self.hits(""), [2, 3])

    def test_crud_outage_and_retry(self):
        def correct(field, value):
            return self.post("correct", file_id=1, field=field, value=value)

        # 没有预先构建的索引时，第一条修正也必须保证未编辑资料可查。
        self.assertEqual(correct("title", "Neontitanium").json["status"], "ok")
        self.assertEqual(self.hits("Neontitanium"), [1])
        self.assertCountEqual(self.hits("Betacobalt"), [2, 3])
        self.assertEqual(correct("keywords", '["Zirconium"]').status_code, 200)
        self.assertEqual(self.hits("Zirconium"), [1])
        detail = self.http.get("/api/document/1").json
        self.assertEqual((detail["title_source"], detail["keywords_source"]), ("overlay", "overlay"))
        self.assertEqual(self.post("exclude", file_id=1).json["status"], "ok")
        self.assertEqual(self.hits("Zirconium"), [])
        self.proc.terminate()
        self.proc.wait(15)
        with self.assertLogs(web.logger, level="WARNING"):
            response = self.post("include", file_id=1)
            self.assertEqual((response.status_code, response.json["status"]), (202, "pending"))
            self.assertEqual(self.post("retry", file_id=1).status_code, 202)
        self.assertTrue(self.http.get("/api/document/1").json["sync_pending"])
        self.assertTrue(any(r["id"] == 1 and r["pending"] for r in self.http.get("/api/overlay/recovery").json))
        self.start_engine()
        self.assertEqual(self.post("retry", file_id=1).json["status"], "ok")
        self.assertEqual(self.hits("Zirconium"), [1])
        self.assertFalse(self.http.get("/api/document/1").json["sync_pending"])
        self.assertEqual(self.db.execute("SELECT DISTINCT last_parsed FROM auto_files").fetchall(), [("parsed",)])

    def test_corrected_keywords_refresh_derived_topic_and_respect_manual_topic(self):
        self.cfg.topics = [TopicConfig({"name": "structure", "subtopics": [
            {"name": "joint", "display_name_ja": "鋼管継手", "keywords": ["継手"]},
        ]})]
        self.assertEqual(self.post("correct", file_id=1, field="keywords", value='["鋼管継手"]').status_code, 200)
        self.assertEqual(self.index.get_document(1).subtopic, ["joint"])
        self.assertEqual(self.post("correct", file_id=1, field="subtopic", value="鋼管継手").status_code, 200)
        self.assertEqual(self.index.get_document(1).subtopic, ["joint"])
        self.assertEqual(self.post("correct", file_id=1, field="subtopic", value="manual").status_code, 200)
        self.assertEqual(self.post("correct", file_id=1, field="keywords", value='[]').status_code, 200)
        self.assertEqual(self.index.get_document(1).subtopic, ["manual"])

    def test_failed_task_is_pending_and_full_rebuild_recovers(self):
        # 让真实引擎接受入队后因主键不匹配拒绝文档。
        IndexerEngine._wait(self.client, self.client.create_index(self.index.uid, {"primaryKey": "wrong"}))
        with self.assertLogs(web.logger, level="WARNING") as logs:
            result = self.post("correct", file_id=1, field="title", value="Helium")
        self.assertEqual(result.status_code, 202)
        self.assertIn("failed", " ".join(logs.output))
        self.assertEqual(self.http.get("/api/document/1").json["title"], "Helium")
        stale = self.http.get("/api/search?q=Helium").json
        self.assertTrue(stale["offline"])
        self.assertEqual(stale["hits"], [])
        self.assertEqual(self.http.get("/api/search?mode=literal&q=Helium").json["hits"][0]["id"], 1)
        IndexerEngine(self.cfg).index_all()
        self.assertEqual(self.hits("Helium"), [1])
        self.assertFalse(self.http.get("/api/document/1").json["sync_pending"])

    def test_concurrent_full_swap_and_save(self):
        OverlayManager(self.cfg).correct(1, "keywords", '["Strontium"]')
        full = IndexerEngine(self.cfg)
        snapshot = full._build_documents
        read = threading.Event()
        release = threading.Event()

        def pause(conn):
            rows = snapshot(conn)
            read.set()
            self.assertTrue(release.wait(15))
            return rows

        with patch.object(full, "_build_documents", side_effect=pause), ThreadPoolExecutor(2) as pool:
            build = pool.submit(full.index_all)
            try:
                self.assertTrue(read.wait(10))
                busy = self.post("correct", file_id=1, field="title", value="Unsaved")
                self.assertEqual((busy.status_code, busy.json["message_key"]), (503, "overlay.busy"))
                self.assertEqual(self.http.get("/api/document/1").json["title"], "Alphaquartz")
                with self.assertLogs(web.logger, level="WARNING"):
                    self.assertEqual(self.post("retry", file_id=1).status_code, 202)
                saving = pool.submit(self.post, "correct", file_id=1, field="title", value="Beryllium")
            finally:
                release.set()
            build.result(15)
            response = saving.result(15)
            if response.status_code == 503:
                # 慢机器上的重建可能超过网页写锁预算，按页面提示重试。
                self.assertEqual(response.json["message_key"], "overlay.busy")
                response = self.post("correct", file_id=1, field="title", value="Beryllium")
            self.assertEqual(response.status_code, 200)
        self.assertEqual(self.hits("Alphaquartz"), [])
        self.assertEqual(self.index.get_document(1).title, "Beryllium")
        self.assertEqual(self.hits("Beryllium"), [1])
        self.assertEqual(self.hits("Strontium"), [1])
        self.assertCountEqual(self.hits("Betacobalt"), [2, 3])
