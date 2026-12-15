"""本机请求与人工连线回归；所有存储和外部调用均隔离。"""

import json
import multiprocessing
import os
import tempfile
import unittest
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from werkzeug.test import EnvironBuilder, run_wsgi_app

from src.web import app as web
from src.web import manual_edges as store


EDGE = dict(source="先輩", source_year=2020, target="学生", target_year=2021)
URL = "/api/lineage/edge"


def _process_add(args):
    path, index = args
    return store.update_edges(path, (str(index), 2020, "B", 2021), remove=False)


class SecurityStorageTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        locales = root / "locales"
        locales.mkdir()
        (locales / "ja.json").write_text('{"language":"ja"}', encoding="utf-8")
        self.cfg = SimpleNamespace(project_root=root, i18n=SimpleNamespace(locales_dir=locales))
        self.enterContext(patch.object(web, "_get_config", return_value=self.cfg))
        self.enterContext(patch.object(web, "_i18n_cache", {}))
        self.enterContext(patch.object(web, "_get_db", side_effect=AssertionError("DB")))
        self.enterContext(patch.object(web, "_get_client", side_effect=AssertionError("index")))
        self.path = web._get_manual_edges_path()
        self.path.parent.mkdir()
        self.http = web.app.test_client()

    def test_locale_allowlist_before_file_access(self):
        for value in ("..%5Coutside", "C:%5Coutside", "..%2Foutside", "ja.json", "CON", "ja:stream"):
            with self.subTest(value=value):
                self.assertEqual(self.http.get("/api/i18n/" + value).status_code, 404)
        for lang in ("en", "ja"):
            self.assertEqual(self.http.get("/api/i18n/" + lang).json, {"language": "ja"})

    def test_rebinding_blocked_for_reads_and_writes(self):
        for host in ("bad.example", "localhost.evil", "localhost@evil", "127.0.0.1:65536",
                     "evil@localhost", "[::1].evil"):
            headers = {"Host": host, "Origin": "http://" + host, "X-Forwarded-Host": "localhost"}
            for method, url in (("GET", "/api/lineage/manual-edges"), ("POST", URL)):
                with self.subTest(host=host, method=method):
                    # 直接送入 WSGI，避免测试客户端先解析畸形 Host 的端口。
                    with closing(EnvironBuilder(path=url, method=method, headers=headers, json=EDGE)) as builder:
                        _, status, _ = run_wsgi_app(web.app, builder.get_environ(), buffered=True)
                    self.assertEqual(status, "403 FORBIDDEN")
        self.assertFalse(self.path.exists())

    def test_foreign_sources_and_plain_forms_denied_on_all_actions(self):
        actions = [("POST", "/api/" + name) for name in
                   ("open-file", "reveal-file", "overlay/correct", "overlay/exclude",
                    "overlay/include", "overlay/relation", "lineage/edge")]
        actions += [("DELETE", "/api/overlay/relation/9"), ("DELETE", URL)]
        for method, url in actions:
            for headers in ({"Origin": "http://evil"}, {"Origin": "null"},
                            {"Origin": "http://localhost:5000"}, {"Origin": "https://localhost"},
                            {"Referer": "http://localhost.evil/page"},
                            {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}):
                with self.subTest(url=url, headers=headers):
                    self.assertEqual(self.http.open(url, method=method, headers=headers,
                                                    json=EDGE).status_code, 403)
            response = self.http.open(url, method=method, data="{}", content_type="text/plain")
            self.assertEqual(response.status_code, 415)
            self.assertIn("error", response.json)

        response = self.http.delete("/api/overlay/relation/9", content_type="text/plain")
        self.assertEqual(response.status_code, 415)

    def test_cli_same_origin_default_ports_and_ipv6(self):
        for base, headers in (("http://localhost", {}), ("http://localhost", {"Origin": "http://localhost:80"}),
                              ("http://127.0.0.1:5000", {"Referer": "http://127.0.0.1:5000/"}),
                              ("http://[::1]:5000", {"Origin": "http://[::1]:5000", "Sec-Fetch-Site": "same-origin"})):
            with self.subTest(base=base):
                self.assertEqual(self.http.post(URL, base_url=base, headers=headers, json=EDGE).json["status"], "added")
                self.assertEqual(self.http.delete(URL, base_url=base, headers=headers, json=EDGE).json["status"], "removed")
        with patch.object(web, "OverlayManager") as mgr:
            mgr.return_value.remove_relation.return_value = {"status": "ok"}
            self.assertEqual(self.http.delete("/api/overlay/relation/1").json["status"], "ok")
            mgr.return_value.remove_relation.assert_called_once_with(1)

    def test_invalid_request_never_creates_file(self):
        for body in ("null", "[]", "{", "{}", json.dumps(dict(EDGE, source_year=True))):
            for method in ("POST", "DELETE"):
                response = self.http.open(URL, method=method, data=body, content_type="application/json")
                self.assertEqual(response.status_code, 400)
                self.assertIn("error", response.json)
        self.assertFalse(self.path.exists())

    def test_local_file_actions_allow_same_origin_and_cli(self):
        target = self.path.parent / "fixture.txt"
        target.touch()
        with patch.object(web, "_file_path_in_scope", return_value=str(target)) as lookup:
            for route, action, headers in (("open-file", "os.startfile", {}),
                                           ("reveal-file", "subprocess.Popen", {"Origin": "http://localhost"})):
                with patch("src.web.app." + action, create=True) as launch:
                    result = self.http.post("/api/" + route, json={"file_id": 7}, headers=headers)
                    self.assertEqual(result.json, {"status": "ok"})
                    lookup.assert_called_with(7)
                    launch.assert_called_once()

    def test_corrupt_or_unreadable_file_blocks_reads_and_both_writes(self):
        for raw in (b"\xff", b"[]x", b"{}", b"[null]", b"[{}]", b"[NaN]",
                    json.dumps([dict(EDGE, source_year=[])]).encode()):
            self.path.write_bytes(raw)
            with self.subTest(raw=raw), self.assertLogs(web.logger, level="ERROR"):
                for response in (self.http.get("/api/lineage/manual-edges"),
                                 self.http.post(URL, json=EDGE), self.http.delete(URL, json=EDGE)):
                    self.assertEqual(response.status_code, 500)
                    self.assertIn("error", response.json)
                self.assertEqual(self.path.read_bytes(), raw)
                self.assertFalse(self.path.with_suffix(".json.bak").exists())
        self.path.unlink()
        self.path.mkdir()
        with self.assertLogs(web.logger, level="ERROR"):
            self.assertEqual(self.http.post(URL, json=EDGE).status_code, 500)

    def test_atomic_backup_legacy_year_and_noop(self):
        self.assertEqual(self.http.get("/api/lineage/manual-edges").json, [])
        legacy = json.dumps([dict(EDGE, source_year="2020", note="旧记录")]).encode()
        self.path.write_bytes(legacy)
        self.assertEqual(self.http.post(URL, json=EDGE).json["status"], "exists")
        self.assertEqual(self.http.delete(URL, json=dict(EDGE, target="x")).json["status"], "not_found")
        self.assertEqual(self.path.read_bytes(), legacy)
        self.assertEqual(self.http.post(URL, json=dict(EDGE, target="x")).json["status"], "added")
        self.assertEqual(self.path.with_suffix(".json.bak").read_bytes(), legacy)
        self.assertEqual(self.http.get("/api/lineage/manual-edges").json[0]["note"], "旧记录")
        self.assertEqual(self.http.delete(URL, json=EDGE).json["status"], "removed")

    def test_failed_replace_or_sync_preserves_original(self):
        original = b"  []\n"
        replace = os.replace

        def fail_commit(src, dst):
            if dst == self.path:
                raise PermissionError("blocked")
            return replace(src, dst)

        for operation in (patch.object(store.os, "replace", side_effect=fail_commit),
                          patch.object(store.os, "fsync", side_effect=OSError("disk full"))):
            self.path.write_bytes(original)
            with operation, self.assertLogs(web.logger, level="ERROR"):
                response = self.http.post(URL, json=EDGE)
            self.assertEqual(response.status_code, 500)
            self.assertIn("error", response.json)
            self.assertEqual(self.path.read_bytes(), original)
            self.assertFalse(set(self.path.parent.iterdir()) - {
                self.path, self.path.with_suffix(".lock"), self.path.with_suffix(".json.bak")})

    def test_threads_do_not_overwrite_concurrent_changes(self):
        def add(index):
            with web.app.test_client() as client:
                return client.post(URL, json=dict(EDGE, target=str(index))).json["status"]

        with ThreadPoolExecutor(max_workers=6) as pool:
            statuses = list(pool.map(add, list(range(12)) * 2))
        self.assertCountEqual(statuses, ["added"] * 12 + ["exists"] * 12)
        self.assertEqual({e["target"] for e in store.read_edges(self.path)}, set(map(str, range(12))))

    def test_separate_processes_preserve_all_updates(self):
        with ProcessPoolExecutor(3, mp_context=multiprocessing.get_context("spawn")) as pool:
            statuses = list(pool.map(_process_add, [(self.path, i) for i in range(9)] * 2))
        self.assertCountEqual(statuses, ["added"] * 9 + ["exists"] * 9)
        self.assertEqual(len(store.read_edges(self.path)), 9)

    def test_concurrent_removals_and_additions(self):
        self.path.write_text(json.dumps([dict(EDGE, target=str(i)) for i in range(6)]), encoding="utf-8")

        def edit(index):
            with web.app.test_client() as client:
                method = "DELETE" if index < 6 else "POST"
                return client.open(URL, method=method, json=dict(EDGE, target=str(index))).json["status"]

        with ThreadPoolExecutor(max_workers=6) as pool:
            statuses = list(pool.map(edit, [0, 6, 1, 7, 2, 8, 3, 9, 4, 10, 5, 11]))
        self.assertCountEqual(statuses, ["added"] * 6 + ["removed"] * 6)
        self.assertEqual({e["target"] for e in store.read_edges(self.path)}, set(map(str, range(6, 12))))


if __name__ == "__main__":
    unittest.main()
