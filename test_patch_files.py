"""Circle Patch laser files: what is accepted, and that sending them again replaces."""
import logging
import unittest
from io import BytesIO

import patch_files as pf

DXF = b"0\nSECTION\n2\nHEADER\n"


class Req:
    def __init__(self, v):
        self.v = v

    def execute(self):
        return self.v


class Drive:
    def __init__(self, have=()):
        self.have, self.made, self.updated = dict(have), [], []

    def files(self):
        return self

    def list(self, q, **k):
        return Req({"files": [{"id": i} for n, i in self.have.items() if f"'{n}'" in q]})

    def create(self, body, **k):
        self.made.append((body["name"], body["parents"]))
        return Req({"id": "new"})

    def update(self, fileId, **k):
        self.updated.append(fileId)
        return Req({"id": fileId})


class PatchFiles(unittest.TestCase):
    def test_check(self):
        ok = [("1840_Engraving_Sheet-of-6.dxf", DXF)]
        self.assertIsNone(pf.check_files("1840", ok)[1])
        for order, files in [("1841", ok), ("18/40", ok), ("1840", []), ("1840", [("1840_x.exe", DXF)]),
                             ("1840", [("1840_a/b.dxf", DXF)]), ("1840", [("1840_a'b.dxf", DXF)]), ("1840", [("1840_x.dxf", b"hello")])]:
            self.assertTrue(pf.check_files(order, files)[1], (order, files))

    def test_lightburn(self):
        lb = b'<?xml version="1.0"?>\n<LightBurnProject AppVersion="2.0.04">'
        ok = [("LASER-1840-JIG.lbrn2", lb), ("LASER-1840-ENGRAVE.lbrn2", lb), ("1840_a.dxf", DXF)]
        self.assertEqual(pf.check_files("1840", ok), (ok, None))
        for n, raw in [("LASER-1841-JIG.lbrn2", lb), ("LASER-1840-CUT.lbrn2", lb), ("LASER-1840-JIG.lbrn2", b"hello"), ("1840_a.lbrn2", lb)]:
            self.assertTrue(pf.check_files("1840", [(n, raw)])[1], n)
        d = Drive({"LASER-1840-JIG.lbrn2": "old"})
        pf.save_files(d, "F", ok)
        self.assertEqual((d.updated, len(d.made)), (["old"], 2))

    def test_replaces(self):
        d = Drive({"1840_a.dxf": "old"})
        self.assertEqual(pf.save_files(d, "F", [("1840_a.dxf", DXF), ("1840_b.dxf", DXF)]), ["1840_a.dxf", "1840_b.dxf"])
        self.assertEqual((d.updated, d.made), (["old"], [("1840_b.dxf", ["F"])]))

    def test_route(self):
        from flask import Flask

        app, d = Flask(__name__), Drive()
        pf.register_routes(app, login_required=lambda f: f, get_drive=lambda: d, logger=logging.getLogger("t"),
                           find_folder=lambda dr, o: "F" if o == "1840" else None)

        def send(o):
            return app.test_client().post(f"/api/headcover-studio/order-laser-files/{o}",
                                          data={"files": [(BytesIO(DXF), f"{o}_a.dxf"), (BytesIO(DXF), f"{o}_b.dxf")]})
        r = send("1840")
        self.assertEqual((r.status_code, len(r.get_json()["saved"])), (200, 2))
        self.assertEqual(send("9999").status_code, 404)


if __name__ == "__main__":
    unittest.main()
