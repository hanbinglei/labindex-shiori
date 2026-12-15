"""使用临时目录和独立 SQLite，模拟 NAS 故障与数据恢复。"""
import io
import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing, redirect_stdout, redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import PropertyMock, patch

from scripts import reset_generated
from src.config import AppConfig
from src.database.schema import init_database
from src.parser.engine import ParserEngine
from src.scanner.engine import ScannerEngine


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "root"
        self.root.mkdir()
        self.config = AppConfig({
            "database": {"path": "test.db"}, "SCAN_ROOTS": [str(self.root)],
            "scanner": {"supported_extensions": [".docx", ".pptx"], "stable_threshold_sec": 0},
        }, self.base)
        init_database(self.config.database.path)
        for stream in (redirect_stdout, redirect_stderr):
            redirect = stream(io.StringIO())
            redirect.__enter__()
            self.addCleanup(redirect.__exit__, None, None, None)

    def sql(self, query, params=()):
        with closing(sqlite3.connect(self.config.database.path)) as conn, conn:
            return conn.execute(query, params).fetchall()

    def file(self, name):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"test")
        return path

    def scan(self):
        return ScannerEngine(self.config).scan_incremental()

    def test_selected_root_only(self):
        missing = self.file("a/lost.docx")
        self.file("ab/outside.docx")
        self.scan()
        self.config.scan_roots = [str(missing.parent)]
        missing.unlink()
        self.assertEqual(self.scan().total_deleted, 1)
        self.assertEqual(self.sql("SELECT status FROM auto_files WHERE filename='outside.docx'"), [("active",)])

    def test_offline_root(self):
        self.file("a.docx")
        self.scan()
        self.root.rename(self.base / "offline")
        self.assertEqual(self.scan().total_deleted, 0)

    def test_directory_read_error(self):
        missing = self.file("child/a.docx")
        self.scan()
        missing.unlink()
        original = os.scandir

        def fail_child(path):
            if Path(path) == missing.parent:
                raise PermissionError("simulated disconnect")
            return original(path)

        with patch("os.scandir", side_effect=fail_child):
            stats = self.scan()
        self.assertGreater(stats.total_errors, 0)
        self.assertEqual(stats.total_deleted, 0)

    def test_filtered_subtree(self):
        self.file("archive/old.docx")
        self.file("202603_lab/current.docx")
        self.scan()
        self.config.scanner.top_level_year_pattern = r"^\d{6}_"
        self.assertEqual(self.scan().total_deleted, 0)
        self.config.scanner.top_level_year_pattern = None
        self.config.scanner.exclude_dirs = ["archive"]
        self.assertEqual(self.scan().total_deleted, 0)

    def test_empty_year_listing_is_inconclusive(self):
        year = self.file("202603_lab/a.docx").parent
        self.config.scanner.top_level_year_pattern = r"^\d{6}_"
        self.scan()
        year.rename(self.base / "unmounted")
        self.assertEqual(self.scan().total_deleted, 0)

    def test_online_root_can_reconcile_while_another_is_offline(self):
        online = self.file("online/lost.docx")
        offline = self.file("offline/keep.docx")
        self.config.scan_roots = [str(online.parent), str(offline.parent)]
        self.scan()
        online.unlink()
        offline.parent.rename(self.base / "unmounted")
        self.assertEqual(self.scan().total_deleted, 1)
        self.assertEqual(self.sql("SELECT filename FROM auto_files WHERE status='active'"),
                         [("keep.docx",)])

    def test_restored_identity(self):
        path = self.file("a.docx")
        self.scan()
        identity = self.sql("SELECT id, first_seen FROM auto_files")[0]
        self.sql("INSERT INTO overlay_corrections(file_id, field_name, corrected_value) VALUES (?, 'title', 'manual')", (identity[0],))
        path.unlink()
        self.assertEqual(self.scan().total_deleted, 1)
        self.file("a.docx")
        self.scan()
        self.assertEqual(self.sql("SELECT id, first_seen FROM auto_files WHERE status='active'"), [identity])
        self.assertEqual(self.sql("SELECT corrected_value FROM overlay_corrections JOIN auto_files ON file_id=auto_files.id"), [("manual",)])

    def test_replacement_during_parse_cannot_overwrite_old_version(self):
        path = self.file("a.docx")
        self.scan()
        parser = ParserEngine(self.config)
        def replace(p):
            path.write_bytes(b"new file contents")
            return {"title":"replacement"}
        with patch("src.parser.engine._import_parser", return_value=replace):
            self.assertEqual(parser.parse_pending()["errors"], 1)
            self.assertEqual(parser.parse_pending()["errors"], 1)
        self.assertFalse(self.sql("SELECT 1 FROM auto_metadata WHERE title='replacement'"))
        self.scan()
        self.assertEqual(self.sql("SELECT id FROM auto_files WHERE status='active'"), [(2,)])

    def test_failed_parse_and_incremental_retry(self):
        self.file("a.docx")
        self.scan()
        parser = ParserEngine(self.config)
        with patch("src.parser.engine._import_parser", return_value=lambda p: {"title": "good", "references": ["ref"]}):
            parser.parse_pending()
        previous = self.sql("SELECT * FROM auto_metadata")
        # 损坏的 DOCX 走真实读取入口。
        self.assertEqual(parser.parse_all()["errors"], 1)
        self.assertEqual(self.sql("SELECT * FROM auto_metadata"), previous)
        self.assertEqual(self.sql("SELECT last_parsed FROM auto_files"), [(None,)])
        with patch("src.parser.engine._import_parser", return_value=lambda p: {"title": "recovered"}):
            self.assertEqual(parser.parse_pending()["parsed"], 1)
        self.assertEqual(self.sql("SELECT title FROM auto_metadata"), [("recovered",)])

    def test_timeout_and_empty_result_retry(self):
        self.file("a.docx")
        self.scan()
        parser = ParserEngine(self.config)
        event = threading.Event()
        with patch("src.parser.engine._import_parser", return_value=lambda p: {"title": "good"}):
            parser.parse_pending()
        previous = self.sql("SELECT * FROM auto_metadata")
        self.config.parser.timeout_per_file = 0
        try:
            with patch("src.parser.engine._import_parser", return_value=lambda p: event.wait(3)):
                self.assertEqual(parser.parse_all()["skipped"], 1)
        finally:
            event.set()
        self.config.parser.timeout_per_file = 5
        with patch("src.parser.engine._import_parser", return_value=lambda p: None):
            self.assertEqual(parser.parse_pending()["skipped"], 1)
        self.assertEqual(self.sql("SELECT * FROM auto_metadata"), previous)
        self.assertEqual(self.sql("SELECT last_parsed FROM auto_files"), [(None,)])

    def test_partial_slide_read_is_retryable(self):
        class BrokenSlide:
            @property
            def shapes(self):
                raise OSError("simulated slide read error")

        self.file("a.pptx")
        self.scan()
        prs = SimpleNamespace(slides=[BrokenSlide()], core_properties=SimpleNamespace())
        with patch("pptx.Presentation", return_value=prs):
            self.assertEqual(ParserEngine(self.config).parse_pending()["errors"], 1)
        self.assertEqual(self.sql("SELECT last_parsed FROM auto_files"), [(None,)])

    def test_first_failure_retains_path_metadata(self):
        self.file("202603_lab/a.docx")
        self.scan()
        parser = ParserEngine(self.config)
        self.assertEqual(parser.parse_pending()["errors"], 1)
        self.assertEqual(self.sql("SELECT academic_year, parsed_at FROM auto_metadata"), [(2025, None)])
        self.assertEqual(parser.parse_pending()["errors"], 1)

    def test_legacy_failure_is_retried(self):
        self.file("a.docx")
        self.scan()
        self.sql("INSERT INTO auto_metadata(file_id, title_source, parsed_at) SELECT id, NULL, 'old' FROM auto_files")
        self.sql("UPDATE auto_files SET last_parsed='old'")
        with patch("src.parser.engine._import_parser", return_value=lambda p: {"title": "ok"}):
            self.assertEqual(ParserEngine(self.config).parse_pending()["parsed"], 1)
        self.assertEqual(ParserEngine(self.config).parse_pending()["parsed"], 0)

    def test_docx_property_failure_and_real_recovery(self):
        from docx import Document

        path = self.file("a.docx")
        doc = Document()
        doc.add_paragraph("Example title with enough characters")
        doc.core_properties.author = "Example Author"
        doc.save(path)
        self.scan()
        parser = ParserEngine(self.config)
        self.assertEqual(parser.parse_pending()["parsed"], 1)
        previous = self.sql("SELECT * FROM auto_metadata")
        with patch("docx.document.Document.core_properties", new_callable=PropertyMock,
                   side_effect=OSError("simulated property read error")):
            self.assertEqual(parser.parse_all()["errors"], 1)
        self.assertEqual(self.sql("SELECT * FROM auto_metadata"), previous)
        self.assertEqual(parser.parse_pending()["parsed"], 1)

    def run_reset(self):
        config = self.base / "config.yaml"
        config.write_text("SCAN_ROOTS: [synthetic]\ndatabase: {path: test.db}\n"
                          "meilisearch: {index_name: test_shiori}\n", encoding="utf-8")
        return reset_generated.main(["--config", str(config), "--confirm"])

    def test_reset_and_rescan_preserve_manual_data(self):
        self.file("a.docx")
        self.file("b.docx")
        self.scan()
        identities = self.sql("SELECT id, path, first_seen FROM auto_files ORDER BY id")
        a, b = [row[0] for row in identities]
        self.sql("INSERT INTO overlay_relations(file_id_a,file_id_b) VALUES (?,?)", (a, b))
        self.sql("INSERT INTO overlay_exclusions(file_id) VALUES (?)", (b,))
        self.sql("INSERT INTO overlay_corrections(file_id,field_name,corrected_value) VALUES (?,'title','mine')", (a,))
        for kind, action in [("citation", "confirm"), ("keyword", "reject")]:
            self.sql("INSERT INTO auto_relations(source_file_id,target_file_id,relation_type) VALUES (?,?,?)", (a,b,kind))
            self.sql("INSERT INTO overlay_relation_actions(source_file_id,target_file_id,relation_type,action) VALUES (?,?,?,?)", (a,b,kind,action))
        manual_tables = ("overlay_relations", "overlay_exclusions", "overlay_corrections", "overlay_relation_actions")
        overlays = [self.sql("SELECT * FROM " + table) for table in manual_tables]
        self.sql("INSERT INTO auto_metadata(file_id,title) VALUES (?,'automatic')", (a,))
        edges = self.base / "data" / "manual_lineage_edges.json"
        edges.parent.mkdir()
        edges.write_bytes(b'[{"source":"A","target":"B"}]')
        with patch("meilisearch.Client") as sdk:
            client = sdk.return_value
            client.index.return_value.get_documents.return_value = SimpleNamespace(total=0, results=[])
            client.index.return_value.delete_all_documents.return_value.task_uid = 12
            client.wait_for_task.return_value.status = "succeeded"
            self.assertEqual(self.run_reset(), 0)
            client.index.assert_called_once_with("test_shiori")
            client.index.return_value.delete_all_documents.assert_called_once_with()
            client.wait_for_task.assert_called_once_with(12, timeout_in_ms=60000)
        self.assertEqual(self.sql("SELECT count(*) FROM auto_files WHERE status='active'"), [(0,)])
        self.assertFalse(self.sql("SELECT * FROM auto_metadata"))
        self.assertEqual(self.sql("SELECT relation_type FROM auto_relations"), [("citation",)])
        self.scan()
        self.assertEqual(self.sql("SELECT id,path,first_seen FROM auto_files WHERE status='active' ORDER BY id"), identities)
        self.assertEqual([self.sql("SELECT * FROM " + table) for table in manual_tables], overlays)
        self.assertEqual(self.sql("PRAGMA foreign_key_check"), [])
        self.assertEqual(edges.read_bytes(), b'[{"source":"A","target":"B"}]')

    def test_reset_search_failure_reports_partial_result(self):
        self.file("a.docx")
        self.scan()
        with patch("meilisearch.Client") as sdk, redirect_stderr(io.StringIO()) as messages:
            sdk.return_value.index.return_value.get_documents.return_value = SimpleNamespace(total=0, results=[])
            sdk.return_value.wait_for_task.return_value = SimpleNamespace(
                status="failed", error={"code": "internal"})
            self.assertEqual(self.run_reset(), 2)
        self.assertIn("test_shiori", messages.getvalue())
        self.assertIn("SQLite reset is complete", messages.getvalue())
        self.assertEqual(self.sql("SELECT status FROM auto_files"), [("deleted",)])

    def test_sqlite_error_rolls_back_before_search(self):
        self.file("a.docx")
        self.scan()
        self.sql("INSERT INTO auto_metadata(file_id,title) SELECT id,'keep' FROM auto_files")
        self.sql("CREATE TRIGGER blocked BEFORE UPDATE ON auto_files BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        with patch("meilisearch.Client") as sdk:
            self.assertEqual(self.run_reset(), 1)
            sdk.assert_not_called()
        self.assertEqual(self.sql("SELECT title FROM auto_metadata"), [("keep",)])
