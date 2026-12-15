"""研究资料袋只保存人工判断，既有资料、文件和检索范围不变。"""
from test_overlay_workflow import OverlayFixture


class StudyTests(OverlayFixture):
    def test_study_versions_and_undo(self):
        api = "/api/studies"
        def change(op, status=200, **data):
            response = self.http.post(api, json=dict(op=op, **data))
            self.assertEqual(response.status_code, status)
            return response.json
        for n in range(10):
            bid = change("create", name=f"study {n}")["selected"]
            change("add", bag_id=bid, version=1, file_id=1)
        change("create", 409, name="study 0")
        def update(op, v, status=200, fid=1, **opts):
            return change(op, status, bag_id=1, version=v, file_id=fid, **opts)
        update("add", 2, 400, True)
        update("add", 2, 409, 5)
        update("add", 2, 409, 4)
        update("add", 2, 200, 2)
        update("note", 3, field="boundary", quote="<p>", location="p.2", role="本論", value="pin")
        update("remove", 3, 409)
        update("remove", 4)
        update("archive", 5)
        update("add", 6, 409)
        update("restore", 6)
        rows = update("add", 7)["bags"]
        self.assertEqual(len(rows), 10)
        self.assertEqual(rows[-1]["members"][0]["notes"]["boundary"]["quote"], "<p>")
        self.assertEqual(rows[0]["members"][0]["notes"], {})
        with self.db:
            self.db.execute("UPDATE auto_files SET status='archived' WHERE id=1")
        old = self.http.get(api).json["bags"][-1]["members"][0]
        self.assertFalse(old["available"])
        self.assertIsNone(old["path"])
        self.assertEqual(old["notes"]["boundary"]["value"], "pin")
        update("note", 8, 409, field="limits", value="changed")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM auto_files").fetchone()[0], 5)

    def test_group_matches_exclude_attachments_and_do_not_count_twice(self):
        def change(**data):
            resp = self.http.post("/api/studies", json=data)
            self.assertEqual(resp.status_code, 200)
            return resp.json
        for name in ("first", "second"):
            bag = change(op="create", name=name)["selected"]
            change(op="add", bag_id=bag, version=1, file_id=1)
            change(op="add", bag_id=bag, version=2, file_id=2)
        def query(q):
            return self.http.get("/api/search",query_string=dict(mode="literal",view="study",q=q)).json
        hits = query("Alpha")
        self.assertEqual((hits["total"],hits["group_total"]), (1,2))
        for folder in hits["groups"]:
            self.assertEqual([x["id"] for x in folder["matches"]], [1])
            self.assertEqual([x["id"] for x in folder["attached"]], [2])
        self.assertEqual(query("Beta")["groups"][-1]["matches"][0]["id"], 3)
        with self.db:
            self.db.execute("INSERT INTO overlay_exclusions(file_id) VALUES(2)")
        self.assertTrue(all(not g["attached"] for g in query("Alpha")["groups"]))
        change(op="archive",bag_id=1,version=3)
        self.assertEqual(query("Alpha")["group_total"], 1)

    def test_selected_sources_are_read_only_and_bound_to_the_file(self):
        from hashlib import sha256
        import fitz
        from docx import Document
        from pptx import Presentation
        files = [self.root / ("selected." + ext) for ext in ("pdf", "docx", "pptx")]
        with fitz.open() as pdf:
            pdf.new_page().insert_text((50, 60), "Blank page")
            pdf.new_page().insert_text((50, 60), "The boundary was pinned.")
            pdf.save(files[0])
        word = Document()
        word.add_heading("Test", 1)
        word.add_paragraph("固定端の境界条件を用いた。")
        word.save(files[1])
        slides = Presentation()
        slides.slides.add_slide(slides.slide_layouts[6])
        slides.slides.add_slide(slides.slide_layouts[0]).shapes.title.text = "边界条件为铰支。"
        slides.save(files[2])
        self.cfg.scan_roots = [str(self.root)]
        self.http.post("/api/studies",json=dict(op="create",name="test"))
        for fid,path in enumerate(files,1):
            digest = sha256(path.read_bytes()).hexdigest()
            with self.db:
                self.db.execute("UPDATE auto_files SET path=?,hash=?,extension=? WHERE id=?",
                                (str(path), digest, path.suffix, fid))
            self.http.post("/api/studies",json=dict(op="add",bag_id=1,version=fid,file_id=fid))
            data = dict(file_id=fid,bag_id=1,field="boundary",hash=digest,number=2)
            def get(**args):
                return self.http.post("/api/studies/passage",json={**data,**args})
            version = self.db.execute("PRAGMA data_version").fetchone()
            self.assertEqual(get(number=1).json["options"], [])
            item = get().json["options"][0]
            self.assertIn("2",item["location"])
            self.assertIn(("pinned","固定端","铰支")[fid-1],item["quote"])
            self.assertEqual(get(number=0).status_code,400)
            self.assertEqual(get(bag_id=99).status_code,409)
            self.cfg.scan_roots = []
            self.assertEqual(get().status_code,404)
            self.cfg.scan_roots = [str(self.root)]
            self.assertEqual(self.db.execute("PRAGMA data_version").fetchone(),version)
            self.assertEqual(sha256(path.read_bytes()).hexdigest(),digest)
            path.write_bytes(b"changed")
            self.assertEqual(get().status_code,409)
        self.assertEqual(self.db.execute("SELECT count(*) FROM study_notes").fetchone()[0], 0)

    def test_candidate_support_and_abstention(self):
        from src.web.passages import candidates
        cases = {"object":"The specimen was a beam.", "quantity":"層間変形角を測定した。",
                 "unit":"The measured value is 10 mm.", "boundary":"支持条件は固定端とした。",
                 "loading":"采用往复加载。", "location":"柱面に変位計を設置した。",
                 "limits":"適用範囲は弾性域である。"}
        for field,quote in cases.items():
            with self.subTest(field=field):
                self.assertEqual(candidates([("p1",quote),("p2","Unrelated text.")],field),
                                 [dict(location="p1",quote=quote)])
                self.assertEqual(candidates([("p1","未記載 "+quote),("p2","Nothing here.")],field),[])

    def test_weak_heading_and_cross_language_fragments_are_not_citations(self):
        from src.web.passages import candidates
        self.assertEqual(candidates([("p2","10 mm")],"unit")[0]["quote"], "10 mm")
        self.assertFalse(candidates([("p1","本カタログの適用範囲は記載のとおりである。")],"limits"))
        self.assertFalse(candidates([("p1","試験体は、中央部に")],"object"))
        self.assertFalse(candidates([("p1","変位計による変形角の測定")],"location"))
        weak = {"object":"表1　試験体一覧", "quantity":"第3章 剛性への影響",
                "unit":"単位について", "boundary":"支承部材を図に示す。",
                "loading":"加力サイクル", "location":"破壊が観測点に近づく場合とした。",
                "limits":"終局限界状態の構造物を対象とした。"}
        for field,quote in weak.items():
            with self.subTest(field=field):
                self.assertEqual(candidates([("p1",quote)],field),[])
