"""选单届时的范围，以及两字日文词的分类依据。"""
from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
import os
import sqlite3
import subprocess
import sys
import json

import yaml
from tempfile import TemporaryDirectory
import unittest

from src.config import AppConfig, SubtopicConfig
from src.database.schema import init_database
from src.indexer.classifier import _classify_document
from src.scanner.engine import ScannerEngine
from src.parser.engine import ParserEngine


class SelectedFolderTests(unittest.TestCase):
    def test_cli_refuses_excluded_roots_and_unknown_correction_target(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = root / "library"
            hidden = library / "202603_lab" / "backup"
            hidden.mkdir(parents=True)
            (root / "config.yaml").write_text(yaml.safe_dump({
                "SCAN_ROOTS": [str(library)], "scanner": {"exclude_dirs": ["backup"]},
            }), encoding="utf-8")
            env = {**os.environ, "LABINDEX_ROOT": str(root), "PYTHONUTF8": "1"}
            def run(*args):
                return subprocess.run([sys.executable, "-B", "-m", "src.main", *args],
                                      cwd=Path(__file__).resolve().parents[1], env=env,
                                      capture_output=True, encoding="utf-8", timeout=30)
            self.assertEqual(run("init").returncode, 0)
            spelling = hidden.with_name("BACKUP") if os.name == "nt" else hidden
            for args in (("scan", "--full"), ("parse", "--force")):
                result = run(*args, "--root", str(spelling))
                self.assertNotEqual(result.returncode, 0)
            result = run("overlay", "correct", "--file-id", "47", "--field", "title", "--value", "new")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(json.loads(result.stdout)["status"], "error")

    def test_selecting_cohort_or_descendant_respects_existing_scope(self):
        with TemporaryDirectory() as tmp, redirect_stdout(StringIO()):
            base = Path(tmp)
            library = base / "materials"
            cfg = AppConfig({
                "database": {"path": "test.db"}, "SCAN_ROOTS": [str(library)],
                "scanner": {"top_level_year_pattern": r"^\d{6}_", "exclude_dirs": ["backup"],
                            "supported_extensions": [".pdf"], "stable_threshold_sec": 0},
            }, base)
            init_database(cfg.database.path)
            for name in ["202603_lab/Smith/a.pdf", "202603_lab/b.pdf", "202503_lab/c.pdf",
                         "202603_lab/backup/private.pdf", "other/wrong.pdf"]:
                p = library / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"fixture")
            current = library / "202603_lab"
            self.assertEqual(ScannerEngine(cfg, str(current)).scan_full().total_new, 2)
            self.assertEqual(ScannerEngine(cfg).scan_incremental().total_new, 1)
            (current / "Smith/a.pdf").unlink()
            self.assertEqual(ScannerEngine(cfg, str(current / "Smith")).scan_incremental().total_deleted, 1)
            for excluded in (current / "backup", library / "other"):
                with self.assertRaisesRegex(ValueError, "目录"):
                    ScannerEngine(cfg, str(excluded)).scan_full()
            with closing(sqlite3.connect(cfg.database.path)) as conn:
                conn.row_factory = sqlite3.Row
                # 曾用更宽规则扫描过的条目也应遵循当前目录过滤。
                conn.execute("INSERT INTO auto_files(path,filename,extension) VALUES(?,?,?)",
                             (str(current / "backup/private.pdf"), "private.pdf", ".pdf"))
                conn.commit()
                if os.name == "nt":
                    for case in ("backup", "BACKUP"):
                        with self.assertRaises(ValueError):
                            ScannerEngine(cfg, str(current / case)).scan_full()
                        excluded = ParserEngine(cfg, str(current / case))
                        excluded._conn = conn
                        with self.assertRaises(ValueError):
                            excluded._get_files_to_parse(True)
                parser = ParserEngine(cfg, str(current))
                parser._conn = conn
                self.assertEqual([Path(r["path"]).name for r in parser._get_files_to_parse(True)], ["b.pdf"])
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM auto_files WHERE status='active'").fetchone()[0], 3)


class ShortKeywordTests(unittest.TestCase):
    def test_short_japanese_seeds_need_subject_evidence(self):
        subs = [SubtopicConfig({"name": name, "keywords": words}) for name, words in [
            ("joint", ["継手", "接合"]), ("grout", ["充填"]), ("loading", ["実験", "試験", "曲げ", "載荷"]),
            ("latin", ["GA"]),
        ]]
        def classify(title, abstract=""):
            return _classify_document(f"{title} {abstract}".lower(), subs, subject=title.lower())
        self.assertEqual(classify("鋼管継手の引張試験"), ["joint", "loading"])
        self.assertEqual(classify("鋼管への充填状況"), ["grout"])
        self.assertEqual(classify("コンクリート充填鋼管の軸耐力"), [])
        self.assertEqual(classify("試験方法の調査", "継手を用いた載荷実験"), [])
        self.assertEqual(classify("測定器の実験", "organization"), [])
