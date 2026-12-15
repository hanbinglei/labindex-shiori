"""用 Flask 的真实路由检查请求契约，隔离数据库、索引和人工连线文件。"""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.web import app as web


class WebApiTests(unittest.TestCase):
    def setUp(self):
        self.http = web.app.test_client()
        cfg = SimpleNamespace(meilisearch=SimpleNamespace(index_name="fixture_only", enabled=True))
        self.enterContext(patch.object(web, "_get_config", return_value=cfg))
        self.client = self.enterContext(patch.object(web, "_get_client")).return_value
        self.index = self.client.index.return_value
        self.enterContext(patch.object(web, "_get_db"))
        doc = dict(id=7, title="abc", extension=".pdf", researcher="A", doc_type="thesis")
        self.enterContext(patch.object(web.search, "snapshot", return_value=("own", {7:"v"}, [(doc, ())])))
        self.index.get_documents.return_value = SimpleNamespace(
            total=1, results=[SimpleNamespace(id=7, shioriLibrary="own", shioriRevision="v")])

    def test_legacy_rejects_wrong_owner_revision_and_filters(self):
        hit = dict(id=7, shioriLibrary="own", shioriRevision="v", title="foreign")
        for query, change in [("", dict(shioriLibrary="foreign")), ("", dict(shioriRevision="old")),
                              ("", dict(id=8)), ("?researcher=B", {}), ("?doc_type=summary", {})]:
            self.index.search.return_value = dict(hits=[dict(hit, **change)], totalHits=1, totalPages=1)
            data = self.http.get("/api/search" + query).json
            self.assertTrue(data["offline"])
            self.assertEqual(data["hits"], [])
        self.index.get_documents.return_value.results[0].shioriLibrary = "foreign"
        self.index.search.reset_mock()
        self.assertTrue(self.http.get("/api/search").json["offline"])
        self.index.search.assert_not_called()

    def test_bad_page_before_search(self):
        for value in ("", "0", "-2", "1.2", "+1", "abc", "١", "2" * 5000, "4294967296", "1&page=2"):
            with self.subTest(value=value[:16]):
                self.assertEqual(self.http.get("/api/search?page=" + value).status_code, 400)
        self.client.index.assert_not_called()

    def test_valid_pages_use_configured_index_and_exact_total(self):
        for page, suffix in ((1, ""), (2, "&page=2")):
            self.index.search.return_value = {
                "hits": [{"id": 7, "shioriLibrary": "own", "shioriRevision": "v", "_formatted": {"title": "<em>ab</em>c"}}],
                "totalHits": 21, "totalPages": 2,
            }
            data = self.http.get("/api/search?q=ab&type=.pdf" + suffix).get_json()
            self.client.index.assert_called_with("fixture_only")
            query, params = self.index.search.call_args.args
            self.assertEqual((query, params["page"], params["hitsPerPage"]), ("ab", page, 20))
            self.assertEqual(params["filter"], "extension = '.pdf'")
            self.assertEqual((data["total"], data["page"], data["pages"]), (21, page, 2))
            self.assertEqual(data["hits"][0]["title_hl"], "<em>ab</em>c")

    def test_out_of_range_and_empty_first_page(self):
        self.index.search.return_value = {"hits": [], "totalHits": 0, "totalPages": 0}
        self.assertEqual(self.http.get("/api/search").status_code, 200)
        self.assertEqual(self.http.get("/api/search?page=2").status_code, 400)

    def test_detail_returns_relative_direction_and_absolute_endpoints(self):
        engine = self.enterContext(patch("src.relation.engine.RelationEngine")).return_value
        base = dict(target_id=2, target_title="Other", target_filename="x", relation_type="citation",
                    confidence="确定", source="auto", detail={"matched_ref": "Entry"})
        rows = [dict(base, direction=d, citing_file_id=a, cited_file_id=b)
                for d, a, b in (("cites", 1, 2), ("cited_by", 2, 1), ("unknown", None, None),
                                (None, None, None))]
        engine.get_relations_for_doc.return_value = rows
        response = self.http.get("/api/relations/1").get_json()
        self.assertEqual(len(response), len(rows))
        for result, row in zip(response, rows):
            for key in ("direction", "citing_file_id", "cited_file_id"):
                self.assertEqual(result[key], row[key])
            self.assertEqual(result["matched_ref"], "Entry")

    def test_lineage_keeps_both_directions_unknown_and_manual(self):
        engine = self.enterContext(patch("src.relation.engine.RelationEngine")).return_value
        conn = Mock()
        conn.execute.return_value.fetchall.return_value = [
            dict(id=i, researcher=name, academic_year=year, title=name, filename=name,
                 degree="M", extension=".pdf", subtopic="") for i, name, year in
            ((1, "A", 2021), (2, "B", 2020))]
        self.enterContext(patch.object(web, "_get_db", return_value=conn))
        self.enterContext(patch.object(web, "_load_manual_edges", return_value=[]))
        base = dict(source_file_id=1, target_file_id=2, relation_type="citation",
                    confidence="确定", detail={}, source="auto")
        engine.get_all_relations.return_value = [
            dict(base, direction=d, citing_file_id=a, cited_file_id=b, source=src)
            for d, a, b, src in (("cites", 1, 2, "auto"), ("cited_by", 2, 1, "auto"),
                                 ("unknown", None, None, "auto"), ("cited_by", 2, 1, "overlay"))]
        edges = self.http.get("/api/lineage").get_json()["researcher_edges"]
        engine.get_all_relations.assert_called_once_with(include_overlay=True)
        self.assertCountEqual([(e["source_researcher"], e["target_researcher"], e["direction"],
                                e["source"]) for e in edges],
                              [("A", "B", "cites", "auto"), ("B", "A", "cites", "auto"),
                               ("A", "B", "unknown", "auto"), ("B", "A", "cites", "overlay")])


if __name__ == "__main__":
    unittest.main()
