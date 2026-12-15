"""默认验证失败反馈；设置 SHIORI_TEST_MEILI 后，增加真实引擎的隔离回归。"""

from contextlib import closing
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import meilisearch

from scripts.reset_generated import clear_search_index
from src.config import AppConfig
from src.database.schema import init_database
from src.indexer.engine import IndexerEngine


class IndexTaskTests(unittest.TestCase):
    def test_result_window_covers_the_eligible_snapshot(self):
        engine = IndexerEngine(Mock())
        index = Mock()
        with patch.object(engine, "_wait"):
            for count in (0, 1000, 1001, 1417):
                with self.subTest(count=count):
                    engine._configure_index(Mock(), index, count)
                    settings = index.update_settings.call_args.args[0]
                    self.assertEqual(settings["pagination"]["maxTotalHits"], max(1000, count))

    def test_failed_and_cancelled_including_task_zero(self):
        for status in ("failed", "canceled"):
            with self.subTest(status=status):
                client = Mock()
                client.wait_for_task.return_value = Mock(status=status, error="test")
                with self.assertRaisesRegex(RuntimeError, status):
                    IndexerEngine._wait(client, Mock(task_uid=0))
                self.assertEqual(client.wait_for_task.call_args.args, (0,))


@unittest.skipUnless(os.environ.get("SHIORI_TEST_MEILI"), "set SHIORI_TEST_MEILI to an engine executable")
class RealSearchTests(unittest.TestCase):
    def test_rebuild_failure_exclusion_and_recovery(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
            engine_path = os.environ["SHIORI_TEST_MEILI"]
            env = dict(os.environ, MEILI_MASTER_KEY="isolated-shiori-test-only")
            proc = subprocess.Popen(
                [engine_path, "--http-addr", f"127.0.0.1:{port}", "--db-path", str(root / "index"), "--no-analytics"],
                cwd=root, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            try:
                client = meilisearch.Client(f"http://127.0.0.1:{port}", env["MEILI_MASTER_KEY"])
                for _ in range(100):
                    try:
                        client.health()
                        break
                    except meilisearch.errors.MeilisearchCommunicationError:
                        time.sleep(0.1)
                cfg = AppConfig.load(str(Path(__file__).resolve().parents[1] / "config.example.yaml"))
                cfg.database.path = str(root / "source.db")
                cfg.meilisearch.index_name = "isolated_test"
                init_database(cfg.database.path)
                engine = IndexerEngine(cfg)
                engine._client = client
                index = client.index(cfg.meilisearch.index_name)
                with closing(sqlite3.connect(cfg.database.path)) as db:
                    db.execute("INSERT INTO auto_files(path,filename,extension) VALUES ('test','test.pdf','.pdf')")
                    db.execute("INSERT INTO auto_metadata(file_id,title) VALUES (1,'UniqueAuditTerm')")
                    db.commit()
                    self.assertEqual(engine.index_all()["pushed"], 1)
                    self.assertEqual(engine.index_incremental()["pushed"], 0)
                    self.assertEqual(index.search("UniqueAuditTerm")["hits"][0]["id"], 1)
                    # 模拟 Meilisearch 拒绝一条非法主键，原索引应能继续检索。
                    with patch.object(engine, "_build_documents", return_value=[{"id": "bad id!"}]):
                        with self.assertRaises(RuntimeError):
                            engine.index_all()
                    self.assertEqual(engine._stats["pushed"], 0)
                    self.assertEqual(index.search("UniqueAuditTerm")["hits"][0]["id"], 1)
                    db.execute("INSERT INTO overlay_exclusions(file_id) VALUES(1)")
                    db.commit()
                    self.assertEqual(engine.index_incremental()["deleted"], 1)
                    self.assertEqual(index.search("UniqueAuditTerm")["hits"], [])
                    db.execute("DELETE FROM overlay_exclusions")
                    db.commit()
                    engine.index_incremental()
                    self.assertEqual(index.search("UniqueAuditTerm")["hits"][0]["id"], 1)
                    # 清理真实引擎时，只清当前库对应的索引。
                    other = client.index("other_project")
                    posted = other.add_documents([{"id": 2, "title": "untouched"}], primary_key="id")
                    self.assertEqual(client.wait_for_task(posted.task_uid).status, "succeeded")
                    cfg.meilisearch.port = port
                    cfg.meilisearch.api_key = env["MEILI_MASTER_KEY"]
                    from src.indexer.publication import library_id
                    with self.assertRaises(RuntimeError):
                        clear_search_index(cfg.meilisearch, "foreign")
                    self.assertEqual(index.search("UniqueAuditTerm")["hits"][0]["id"], 1)
                    clear_search_index(cfg.meilisearch, library_id(db))
                    self.assertEqual(index.search("UniqueAuditTerm")["hits"], [])
                    self.assertEqual(other.search("untouched")["hits"][0]["id"], 2)
            finally:
                proc.terminate()
                proc.wait(timeout=15)
