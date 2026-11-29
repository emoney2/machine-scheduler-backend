"""Headcover Studio presentation PDF -> the order form's JR presentation reader."""
import io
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
