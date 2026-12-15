"""用独立 SQLite 夹具核对年份修正、可见集合、索引字段及搜索契约。"""

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from src.config import AppConfig
from src.database.schema import init_database
from src.indexer.engine import IndexerEngine
from src.web import app as web


class YearFilterTests(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        cfg = AppConfig.load(str(Path(__file__).resolve().parents[1] / "config.example.yaml"))
        cfg.database.path = str(Path(scratch) / "fixture.db")
        self.cfg = cfg
        init_database(cfg.database.path)
        self.enterContext(patch.object(web, "_get_config", return_value=cfg))
        self.http = web.app.test_client()
        with closing(sqlite3.connect(cfg.database.path)) as db:
            for doc_id, doc_year, academic, status in [
                (1, 2019, 2021, "active"), (2, 2019, 2023, "active"),
                (3, 2024, 2023, "active"), (4, None, 2021, "active"),
                (5, 1991, 1990, "deleted"), (6, 1993, 1992, "active"),
                (7, None, None, "active"), (8, 2018, 2022, "active")
            ]:
                db.execute("INSERT INTO auto_files(id,path,filename,extension,status) VALUES (?,?,?,?,?)",
                           (doc_id, str(doc_id), "file.pdf", ".pdf", status))
                db.execute("INSERT INTO auto_metadata(file_id,year,academic_year) VALUES (?,?,?)",
                           (doc_id, doc_year, academic))
            db.execute("INSERT INTO overlay_exclusions(file_id) VALUES (6)")
            db.execute("INSERT INTO overlay_corrections(file_id,field_name,corrected_value) "
                       "VALUES (8,'year','unknown'), (8,'academic_year','2021')")
            db.commit()
        # 实际修正入口：与自动年份相同的文本值应合并为同一个整数桶。
        with patch.object(IndexerEngine, "sync_file", autospec=True) as sync:
            response = self.http.post("/api/overlay/correct", json={"file_id": 1, "field": "year", "value": "2024"})
            self.assertEqual(sync.call_args.args[1], 1)
        self.assertEqual(response.get_json()["status"], "ok")

    def test_missing_year_list_matches_dashboard_without_academic_fallback(self):
        rows = self.http.get("/api/missing-years").json
        self.assertEqual({row["id"] for row in rows}, {4, 7, 8})
        self.assertEqual(self.http.get("/api/stats").json["missing_year"], len(rows))

    def test_timeline_counts_effective_years_and_config_has_only_eligible_values(self):
        for basis, expected in [
            ("year", {2019: 1, 2024: 2}), ("academic_year", {2021: 3, 2023: 2})
        ]:
            with self.subTest(basis=basis):
                url = "/api/timeline" if basis == "year" else "/api/timeline?basis=academic_year"
                self.assertEqual(self.http.get(url).get_json(),
                                 [{"year": year, "count": n} for year, n in expected.items()])
                self.assertEqual(self.http.get("/api/config").get_json()[basis + "s"], list(expected))
        self.assertEqual(self.http.get("/api/timeline?basis=nope").status_code, 400)

    def test_index_and_detail_preserve_both_numeric_years_and_nulls(self):
        with closing(web._get_db()) as db:
            docs = IndexerEngine(self.cfg)._build_documents(db)
        expected = {1: (2024, 2021), 2: (2019, 2023), 3: (2024, 2023),
                    4: (None, 2021), 7: (None, None), 8: (None, 2021)}
        self.assertEqual({d["id"]: (d["year"], d["academic_year"]) for d in docs}, expected)
        for doc_id, pair in expected.items():
            detail = self.http.get(f"/api/document/{doc_id}").get_json()
            self.assertEqual((detail["year"], detail["academic_year"]), pair)

    def test_search_combines_filters_retains_paging_and_clears_independently(self):
        index = self.enterContext(patch.object(web, "_get_client")).return_value.index.return_value
        from types import SimpleNamespace
        with closing(web._get_db()) as db:
            owner, revisions, _ = web.search.snapshot(db, self.cfg)
        index.get_documents.return_value = SimpleNamespace(total=len(revisions), results=[
            SimpleNamespace(id=i, shioriLibrary=owner, shioriRevision=v) for i, v in revisions.items()])
        index.search.return_value = {"hits": [{"id": 1, "shioriLibrary": owner, "shioriRevision": revisions[1]}],
                                     "totalHits": 22, "totalPages": 2}
        for query, expected in [
            ("year=2024&academic_year=2021", "year = 2024 AND academic_year = 2021"),
            ("year=2024&academic_year=", "year = 2024"),
            ("year=&academic_year=2021", "academic_year = 2021"), ("", None)
        ]:
            data = self.http.get(f"/api/search?q=paper&page=2&{query}").get_json()
            keyword, params = index.search.call_args.args
            self.assertEqual((keyword, params["page"], params.get("filter")), ("paper", 2, expected))
            hit = data["hits"][0]
            self.assertEqual((hit["year"], hit["academic_year"]), (2024, 2021))

    def test_invalid_filter_never_broadens_search(self):
        client = self.enterContext(patch.object(web, "_get_client"))
        for query in ("year=unknown", "academic_year=1.5", "year=2024&year=2023", "year=0"):
            self.assertEqual(self.http.get("/api/search?" + query).status_code, 400)
        client.assert_not_called()
        for value in (None, 2.5, True, "unknown"):
            response = self.http.post("/api/overlay/correct", json={"file_id": 1, "field": "year", "value": value})
            self.assertEqual(response.get_json()["status"], "error")
