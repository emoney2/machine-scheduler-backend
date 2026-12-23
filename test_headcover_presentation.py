"""Headcover Studio presentation PDF -> the order form's JR presentation reader."""
import io
import json
import unittest

from PIL import Image

import headcover_studio as hs
from jrco_presentation import inspect_presentation


def _jpeg(color):
    b = io.BytesIO()
    Image.new("RGB", (1536, 1136), color).save(b, "JPEG")
    return b.getvalue()


class HeadcoverPresentationTests(unittest.TestCase):
    def test_pdf_round_trips_through_order_reader(self):
        manifest = {"schemaVersion": 1, "presentationId": "p1", "designs": [
            {"page": 1, "designId": "d1", "productType": "wine_tote", "flatPngDriveFileId": "F1",
             "flatPngSha256": "a" * 64, "designName": "Camo Text", "furColorName": "Light Grey Fur",
             "materials": [{"category": "Classic Leather", "colorName": "Navy Blue", "name": "Luscious Navy"}]},
            {"page": 2, "designId": "d2", "productType": "driver", "flatPngDriveFileId": "F2", "flatPngSha256": "b" * 64},
        ]}
        pdf = hs.build_presentation_pdf([_jpeg("red"), _jpeg("blue")], manifest, "Club")
        info = inspect_presentation(pdf, "Club.pdf")
        self.assertTrue(info["ok"])
        d = info["designs"][0]
        self.assertEqual((d["productType"], d["designName"], d["furColorName"]), ("wine_tote", "Camo Text", "Light Grey Fur"))
        self.assertEqual(d["materials"][0]["name"], "Luscious Navy")
        self.assertEqual(info["designs"][1]["flatPngDriveFileId"], "F2")

    def test_quantity_due_date_and_club_pass_through(self):
        manifest = {"schemaVersion": 1, "presentationId": "p", "club": "Peachtree Golf Club", "designs": [
            {"page": 1, "designId": "d1", "productType": "driver", "flatPngDriveFileId": "F", "flatPngSha256": "a" * 64,
             "quantity": 24, "dueDate": "2027-01-15"},
            {"page": 2, "designId": "d2", "productType": "driver", "flatPngDriveFileId": "G", "flatPngSha256": "b" * 64,
             "quantity": "x", "dueDate": "next week"}]}
        info = inspect_presentation(hs.build_presentation_pdf([_jpeg("red"), _jpeg("red")], manifest), "a.pdf")
        self.assertEqual(info["club"], "Peachtree Golf Club")
        self.assertEqual((info["designs"][0]["quantity"], info["designs"][0]["dueDate"]), (24, "2027-01-15"))
        self.assertEqual((info["designs"][1]["quantity"], info["designs"][1]["dueDate"]), (None, ""))

    def test_pdf_filename_does_not_overwrite(self):
        import datetime
        day = datetime.date(2026, 11, 29)
        first = hs.presentation_filename("Peachtree GC", "picks", [], day)
        self.assertEqual(first, "Peachtree GC – Headcover Picks – 2026-11-29.pdf")
        self.assertEqual(hs.presentation_filename("Peachtree GC", "picks", [first], day),
                         "Peachtree GC – Headcover Picks – 2026-11-29 (2).pdf")


class StudioRecipeTests(unittest.TestCase):
    def test_recipe_designs_and_logo_round_trip(self):
        b = io.BytesIO(); Image.new("RGBA", (40, 40), (0, 80, 0, 255)).save(b, "PNG"); logo = b.getvalue()
        manifest = {"schemaVersion": 1, "presentationId": "p", "club": "Peachtree",
                    "studio": {"v": 1, "club": "Peachtree", "logoMap": [], "logoFile": hs.STUDIO_LOGO_FILE, "courseFile": ""},
                    "designs": [{"page": 1, "designId": "d1", "productType": "driver", "designName": "Camo",
                                 "studio": {"spec": {"product": "Driver", "roles": []}, "logoScale": 2.2}}]}
        pdf = hs.build_presentation_pdf([_jpeg("red")], manifest, extra_files={hs.STUDIO_LOGO_FILE: logo})
        info = inspect_presentation(pdf, "a.pdf")
        self.assertTrue(info["ok"])
        d = info["designs"][0]
        self.assertEqual((d["idKind"], d["studio"]["logoScale"]), ("studio", 2.2))
        self.assertTrue(info["studio"]["logoDataUrl"].startswith("data:image/png;base64,"))


class ShareTests(unittest.TestCase):
    def setUp(self):
        import logging
        from flask import Flask
        self.files = {}
        files = self.files

        class Call:
            def __init__(self, fn):
                self.fn = fn

            def execute(self):
                return self.fn()

        class Files:
            def list(self, q="", **k):
                if "in parents" in q:
                    fid = q.split("'")[1]
                    return Call(lambda: {"files": [dict(id=i, **f) for i, f in files.items() if f.get("parent") == fid and not f.get("trashed")]})
                key = q.split("key='")[1].split("'")[0]
                tok = q.split("value='")[1].split("'")[0]
                return Call(lambda: {"files": [dict(id=i, **f) for i, f in files.items() if f.get("appProperties", {}).get(key) == tok]})

            def update(self, fileId, body=None, media_body=None, **k):
                def run():
                    body2 = dict(body or {})
                    if "appProperties" in body2:   # Drive merges appProperties
                        files[fileId]["appProperties"] = {**files[fileId].get("appProperties", {}), **body2.pop("appProperties")}
                    files[fileId].update(body2)
                    if media_body is not None:
                        files[fileId]["updated"] = True
                    return {}
                return Call(run)

        class Drive:
            def files(self):
                return Files()

        def upload(stream, name, mime, fid, resumable=False):
            i = f"f{len(files)}"
            files[i] = {"name": name, "parent": fid, "data": stream.read()}
            return {"id": i}
        app = Flask(__name__)
        hs.register_routes(app, login_required=lambda f: f, get_drive=lambda: Drive(), send_cached_json=None, material_rows=None,
                           list_children=lambda d, p: [{"id": "CS", "name": "CustomerShares", "mimeType": hs.FOLDER_MIME}],
                           create_folder=lambda d, n, p: "NEW", upload_bytes=upload, logger=logging.getLogger())
        self.c = app.test_client()

    def test_share_then_page(self):
        tok = "AbCdEfGhIjKlMnOpQrSt"
        self.assertIn("opening", self.c.get(f"/share/{tok}").get_data(as_text=True))
        self.assertEqual(self.c.get(f"/share/{tok}/status").get_json(), {"ready": False})
        r = self.c.post("/api/headcover-studio/share", data={"token": tok, "club": "Peachtree Golf Club", "page0": (io.BytesIO(_jpeg("red")), "a.jpg")})
        self.assertEqual(r.status_code, 200)
        (f,) = self.files.values()
        self.assertEqual((f["parent"], f["name"]), ("CS", "Peachtree Golf Club – JR & Co. Headcover Designs.pdf"))
        self.assertNotIn(b"jrco-manifest", f["data"])
        r = self.c.get(f"/share/{tok}")   # ready: the link goes straight to the PDF
        self.assertEqual((r.status_code, r.headers["Location"].endswith(f"{tok}/file")), (302, True))
        self.assertEqual(self.c.get(f"/share/{tok}/status").get_json(), {"ready": True})
        # a second save updates the same file (same link, latest designs)
        import sys, types
        g = types.ModuleType("googleapiclient"); h = types.ModuleType("googleapiclient.http")
        h.MediaIoBaseUpload = lambda *a, **k: object(); sys.modules.setdefault("googleapiclient", g); sys.modules.setdefault("googleapiclient.http", h)
        self.c.post("/api/headcover-studio/share", data={"token": tok, "club": "Peachtree Golf Club", "page0": (io.BytesIO(_jpeg("blue")), "a.jpg")})
        self.assertEqual(len(self.files), 1)

    def test_design_number_sessions(self):
        import sys, types
        g = types.ModuleType("googleapiclient"); h = types.ModuleType("googleapiclient.http")
        h.MediaIoBaseUpload = lambda *a, **k: object(); sys.modules.setdefault("googleapiclient", g); sys.modules.setdefault("googleapiclient.http", h)
        r = self.c.post("/api/headcover-studio/studio-session", data={"number": "482913", "key": "s1", "name": "Peachtree", "data": (io.BytesIO(json.dumps({"designs": [], "logo": "x" * 900000}).encode()), "s.json")})
        self.assertEqual(r.get_json(), {"ok": True, "number": "482913"})
        self.assertEqual(self.c.post("/api/headcover-studio/studio-session", data={"number": "482913", "key": "s1", "name": "Peachtree", "data": "{}"}).status_code, 200)
        r = self.c.post("/api/headcover-studio/studio-session", data={"number": "482913", "key": "other", "name": "X", "data": "{}"})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.c.post("/api/headcover-studio/studio-session", data={"number": "12", "data": "{}"}).status_code, 400)
        self.assertEqual(len([f for f in self.files.values() if f.get("appProperties", {}).get("jrDesignNo")]), 1)

    def test_design_notes_are_emailed_once(self):
        import sys, types
        g = types.ModuleType("googleapiclient"); h = types.ModuleType("googleapiclient.http")
        h.MediaIoBaseUpload = lambda *a, **k: object(); sys.modules.setdefault("googleapiclient", g); sys.modules.setdefault("googleapiclient.http", h)
        mails, ok = [], [False]

        class Portal:
            admin_email = "me@x.com"

            def design_saved(self, n):
                pass

            def mail(self, to, subject, title, inner, text, cc=None):
                mails.append((to, subject, inner, text, cc))
                return ok[0]
        self.c.application.extensions["jrco_portal"] = Portal()

        def save(notes):
            d = {"number": "D1001", "key": "k1", "name": "Peachtree", "data": "{}"}
            if notes is not None:
                d["notes"] = json.dumps(notes)
            return self.c.post("/api/headcover-studio/studio-session", data=d).get_json()
        a = [{"letter": "B", "design": "Camo Driver", "text": "Wants a <tassel>"}]
        self.assertNotIn("notesEmail", save(None))
        self.assertNotIn("notesEmail", save([{"letter": "A", "text": "  "}]))
        self.assertEqual(save(a)["notesEmail"], "failed")   # the session is still saved, and it tries again next time
        ok[0] = True
        self.assertEqual(save(a)["notesEmail"], "sent")
        self.assertNotIn("notesEmail", save(a))   # the same notes aren't sent twice
        self.assertEqual(save(a + [{"letter": "C", "design": "Belt", "text": "Longer"}])["notesEmail"], "sent")
        self.assertEqual((len(mails), mails[1][0], mails[1][4]), (3, "me@x.com", None))
        self.assertIn("D1001-B · Camo Driver", mails[1][2])
        self.assertIn("&lt;tassel&gt;", mails[1][2])

    def test_design_numbers_in_order_and_designs_list(self):
        import sys, types
        g = types.ModuleType("googleapiclient"); h = types.ModuleType("googleapiclient.http")
        h.MediaIoBaseUpload = lambda *a, **k: object(); sys.modules.setdefault("googleapiclient", g); sys.modules.setdefault("googleapiclient.http", h)
        n1 = self.c.post("/api/headcover-studio/design-number", data={"key": "k1", "name": "Peachtree"}).get_json()["number"]
        n2 = self.c.post("/api/headcover-studio/design-number", data={"key": "k2", "name": "Oakmont"}).get_json()["number"]
        self.assertEqual((n1, n2), ("D1001", "D1002"))
        self.assertEqual(self.c.post("/api/headcover-studio/design-number", data={"key": "k1"}).get_json()["number"], "D1001")
        self.assertEqual(self.c.get("/api/headcover-studio/studio-sessions").get_json()["sessions"], [])   # claimed, not saved yet
        r = self.c.post("/api/headcover-studio/studio-session", data={"number": "d1001", "key": "k1", "name": "Peachtree", "count": "4", "locked": "2",
                                                                       "data": (io.BytesIO(b'{"designs": []}'), "s.json")})
        self.assertEqual(r.get_json()["number"], "D1001")
        self.assertEqual(self.c.post("/api/headcover-studio/studio-session/D1001/ordered", data={"letter": "c", "order": "1234"}).status_code, 200)
        rows = self.c.get("/api/headcover-studio/studio-sessions").get_json()["sessions"]
        self.assertEqual([(x["number"], x["club"], x["count"], x["locked"], x["orders"]) for x in rows], [("D1001", "Peachtree", 4, 2, {"C": "1234"})])
        # saving again keeps the order link
        self.c.post("/api/headcover-studio/studio-session", data={"number": "D1001", "key": "k1", "name": "Peachtree", "count": "5",
                                                                  "data": (io.BytesIO(b"{}"), "s.json")})
        self.assertEqual(self.c.get("/api/headcover-studio/studio-sessions").get_json()["sessions"][0]["orders"], {"C": "1234"})

    def test_drafts_sync_between_devices(self):
        import sys, types
        g = types.ModuleType("googleapiclient"); h = types.ModuleType("googleapiclient.http")
        h.MediaIoBaseUpload = lambda *a, **k: object(); sys.modules.setdefault("googleapiclient", g); sys.modules.setdefault("googleapiclient.http", h)
        put = lambda **f: self.c.post("/api/headcover-studio/draft", data={"data": (io.BytesIO(b'{"designs": []}'), "s.json"), **f})
        self.assertEqual(put(id="s1abc", name="Peachtree", updated="100", count="5", locked="2").get_json(), {"ok": True})
        put(id="s2xyz", name="Oakmont", updated="300", count="3", designNo="d1004",
            thumb=(io.BytesIO(b"\xff\xd8\xff" + b"0" * 50), "t.jpg"))
        rows = self.c.get("/api/headcover-studio/drafts").get_json()["drafts"]
        self.assertEqual([(r["id"], r["name"], r["count"], r["designNo"]) for r in rows], [("s2xyz", "Oakmont", 3, "D1004"), ("s1abc", "Peachtree", 5, None)])
        # an older copy from another device doesn't replace a newer one
        self.assertTrue(put(id="s2xyz", name="Old", updated="200").get_json().get("stale"))
        self.assertEqual(put(id="s1abc", name="Peachtree CC", updated="400").get_json(), {"ok": True})
        rows = self.c.get("/api/headcover-studio/drafts").get_json()["drafts"]
        self.assertEqual([(r["id"], r["name"]) for r in rows], [("s1abc", "Peachtree CC"), ("s2xyz", "Oakmont")])
        # drafts never count as saved designs (so never reach the Client Portal)
        self.assertEqual(self.c.get("/api/headcover-studio/studio-sessions").get_json()["sessions"], [])
        self.assertEqual(self.c.delete("/api/headcover-studio/draft/s2xyz").get_json(), {"ok": True})
        self.assertEqual([r["id"] for r in self.c.get("/api/headcover-studio/drafts").get_json()["drafts"]], ["s1abc"])
        self.assertEqual(put(id="../x", updated="1").status_code, 400)

    def test_bad_token(self):
        self.assertEqual(self.c.get("/share/..%2f..").status_code, 404)
        self.assertEqual(self.c.post("/api/headcover-studio/share", data={"token": "short"}).status_code, 400)


class FetchImageTests(unittest.TestCase):
    def test_blocks_private_and_non_web_links(self):
        for url in ["file:///etc/passwd", "http://127.0.0.1/x.png", "http://localhost/x.png", "http://169.254.169.254/latest", "ftp://x/y"]:
            with self.assertRaises(ValueError):
                hs.fetch_image(url, get=lambda *a, **k: self.fail("should not fetch"))

    def test_follows_redirect_and_sniffs_type(self):
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 100

        class R:
            def __init__(self, code, headers, body=b""):
                self.status_code, self.headers, self.body = code, headers, body

            def iter_content(self, n):
                yield self.body

        calls = []

        def get(url, **k):
            calls.append(url)
            return R(302, {"Location": "/img.png"}) if len(calls) == 1 else R(200, {"Content-Type": "application/octet-stream"}, png)
        import unittest.mock as m
        with m.patch.object(hs, "_public_host", lambda h: True):
            data, mime = hs.fetch_image("https://example.com/a", get=get)
        self.assertEqual((mime, calls[1]), ("image/png", "https://example.com/img.png"))


if __name__ == "__main__":
    unittest.main()


class CustomArtConvertTest(unittest.TestCase):
    def test_png_jpg_and_bad(self):
        import io as _io
        from PIL import Image
        import headcover_studio as hs
        b = _io.BytesIO(); Image.new("RGB", (400, 300), "red").save(b, "JPEG", dpi=(150, 150))
        png, w, h, dpi = hs.convert_art(b.getvalue(), "a.jpg")
        self.assertTrue(png.startswith(b"\x89PNG")); self.assertEqual((w, h, dpi), (400, 300, 150))
        b = _io.BytesIO(); Image.new("RGBA", (50, 40), (0, 0, 0, 0)).save(b, "PNG")
        self.assertEqual(hs.convert_art(b.getvalue())[1:3], (50, 40))
        with self.assertRaises(ValueError):
            hs.convert_art(b"not an image")
        self.assertTrue(hs.art_preview(png, 100).startswith(b"\x89PNG"))
