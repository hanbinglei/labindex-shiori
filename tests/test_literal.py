"""六字段查询、版本缓存和本地入口隔离。"""
from io import BytesIO
from unittest.mock import patch

from test_overlay_workflow import OverlayFixture
from src import launcher


class SearchTests(OverlayFixture):
    def query(self, q="", **filters):
        return self.http.get("/api/search", query_string=dict(mode="literal", q=q, **filters)).json

    def test_snapshot_rollbacks_and_exclusions(self):
        with patch("src.indexer.engine.IndexerEngine._get_client", side_effect=AssertionError):
            self.assertEqual(self.query()["total"], 3)
            self.db.execute("UPDATE auto_metadata SET title='pending'")
            self.assertEqual(self.query("pending")["total"], 0)
            self.db.rollback()
            with self.db:
                self.db.execute("INSERT INTO overlay_exclusions(file_id) VALUES(2)")
                self.db.execute("INSERT INTO overlay_corrections(file_id,field_name,corrected_value)"
                                " VALUES(1,'title','ＡＢＣ')")
            self.assertEqual(self.query("Beta")["total"], 1)
            self.assertEqual(self.query("abc")["hits"][0]["id"], 1)
            self.assertEqual(self.query("Alpha")["total"], 0)
            self.assertEqual(self.query("hidden")["total"], 0)

    def test_words_and_snippets(self):
        with self.db:
            self.db.execute("""UPDATE auto_metadata SET researcher='Test',doc_type='thesis',
                year=2002,academic_year=2001,authors='["Writer"]', keywords='["ＣＦＴ"]',
                abstract=? WHERE file_id=1""", ("㈱"*120+"仕口・高力ボルト",))
        for q in ("仕口 CFT", "ｃｆｔ 仕口", "Alpha Test writer CFT 高力ﾎﾞﾙﾄ report"):
            hits = self.query(q, researcher="Test", doc_type="thesis", year=2002, academic_year=2001)["hits"]
            self.assertEqual([d["id"] for d in hits], [1])
            self.assertIn("仕口", next(m["excerpt"] for m in hits[0]["matches"] if "abstract" in m["fields"]))
        for q in ("CFT Beta", "CFT missing", "thesis"):
            self.assertEqual(self.query(q)["total"], 0)
        self.assertEqual(self.query("cft", year=2001)["total"], 0)
        self.assertEqual(self.query("cft", researcher="other")["total"], 0)
        for spec in ("mode=x", "mode=literal&page=2", "mode=literal&mode=related"):
            self.assertEqual(self.http.get("/api/search?"+spec).status_code, 400)

    def test_related_labels_only_describe_literal_evidence(self):
        from src.web.search import snapshot, result
        import sqlite3
        self.db.row_factory = sqlite3.Row
        row = snapshot(self.db,self.cfg)[2][0]
        self.assertEqual(result(row,["alpha","unknown"])["related_reason"], "partial")
        self.assertEqual(result(row,["unknown"])["related_reason"], "engine_only")
        self.assertNotIn("related_reason",result(row,["alpha"]))

    def test_foreign_web_instance(self):
        with patch.object(launcher, "urlopen", return_value=BytesIO(b'{"topics":[]}')):
            with self.assertRaises(RuntimeError):
                launcher.ready("http://localhost/", "topics", "ours")
