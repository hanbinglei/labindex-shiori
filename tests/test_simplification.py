"""精简后的桌面检索、分类、维护入口及兼容规则。"""
import sqlite3
from pathlib import Path
from unittest.mock import patch

from test_overlay_workflow import OverlayFixture
from src import launcher, main
from src.config import AppConfig, TopicConfig
from src.indexer.classifier import classify_documents
from src.indexer.engine import IndexerEngine
from src.relation.engine import RelationEngine
from src.relation import upgrade


class SimplificationTests(OverlayFixture):
    def test_local_only_edits_keep_recovery_and_language(self):
        self.cfg.meilisearch.enabled = False
        self.cfg.i18n.default_language = "zh"
        self.assertIn('<html lang="zh"', self.http.get("/").text)
        with patch.object(IndexerEngine, "_get_client", side_effect=AssertionError) as client:
            result = self.post("correct", file_id=1, field="title", value="Changed").json
            self.assertTrue(result["local_only"])
            self.assertEqual(self.http.get("/api/search?mode=literal&q=Changed").json["total"], 1)
            self.assertFalse(self.http.get("/api/config").json["related_enabled"])
            self.assertEqual(self.http.get("/api/index-status").json["status"], "disabled")
            self.assertFalse(self.http.get("/api/document/1").json["sync_pending"])
            self.assertEqual(self.post("exclude", file_id=1).status_code, 200)
            rows = self.http.get("/api/overlay/recovery").json
            self.assertEqual({r["id"] for r in rows}, {1, 5})
            self.assertFalse(any(r["pending"] for r in rows))
            self.assertEqual(self.post("include", file_id=1).status_code, 200)
            client.assert_not_called()
        self.cfg.meilisearch.enabled = True
        self.assertTrue(self.http.get("/api/document/1").json["sync_pending"])

    def test_classification_preview_and_repeat(self):
        self.cfg.topics = [TopicConfig({"name":"a", "subtopics":[{"name":"A","keywords":["Alpha"]}]})]
        self.cfg.i18n.default_language = "zh"
        self.db.row_factory = sqlite3.Row
        with self.db:
            self.db.execute("UPDATE auto_metadata SET subtopic='未分类' WHERE file_id=2")
            before = self.db.total_changes
            self.assertEqual(self.http.get("/api/stats").json["unclassified"], 3)
            preview = classify_documents(self.db, self.cfg, preview=True)
            self.assertEqual(self.db.total_changes, before)
            self.assertEqual(classify_documents(self.db, self.cfg), preview)
            # search_version 触发器也会写行，直接按变更的文档核对。
            topics = dict(self.db.execute("SELECT file_id,subtopic FROM auto_metadata"))
            self.assertEqual(preview["changed"], 4)
            self.assertEqual(topics, {1:"A", 2:"未分類", 3:"未分類", 4:None, 5:"未分類"})
            before = self.db.total_changes
            self.assertEqual(classify_documents(self.db, self.cfg)["changed"], 0)
            self.assertEqual(self.db.total_changes, before)
        self.assertEqual(self.http.get("/api/stats").json["unclassified"], 2)
        with patch("src.config.get_config",return_value=self.cfg), patch.object(IndexerEngine,"index_all"), \
                patch("src.indexer.classifier.classify_all") as classify:
            main.cmd_index(type("Args", (), {"full": True})())
            classify.assert_not_called()

    def test_local_update_and_launch_skip_engine(self):
        self.cfg.meilisearch.enabled = False
        with patch.object(AppConfig,"load",return_value=self.cfg), patch.object(launcher,"ensure_search") as ensure, \
                patch("sys.argv",["launcher","update"]), patch.object(launcher.subprocess,"call",side_effect=[1,0]) as run:
            self.assertEqual(launcher.main(), 1)
            self.assertEqual([c.args[0][3:] for c in run.call_args_list], [["relation"],["classify","--apply"]])
            ensure.assert_not_called()
        with patch.object(AppConfig,"load",return_value=self.cfg), patch.object(launcher,"ensure_search") as ensure, \
                patch("sys.argv",["launcher"]), patch.object(launcher,"ready",return_value=True), \
                patch.object(launcher.webbrowser,"open"), patch("builtins.input",return_value="0") as prompt:
            self.assertEqual(launcher.main(), 0)
            prompt.assert_called_once()
            ensure.assert_not_called()

    def test_unused_threshold_and_extended_patterns(self):
        cfg = AppConfig.load(str(Path(__file__).resolve().parents[1] / "config.example.yaml"))
        self.assertEqual(RelationEngine(cfg)._extract_succession_info("柱継手 続報"), ("柱継手", "続報"))
        self.assertNotEqual(upgrade.fingerprint(cfg), upgrade._digest(vars(cfg.relation)))
        value = upgrade.fingerprint(cfg)
        cfg.relation.title_similarity_threshold = 0.123
        self.assertEqual(upgrade.fingerprint(cfg), value)
        cfg.relation.title_similarity_enabled = True
        self.assertNotEqual(upgrade.fingerprint(cfg), value)
