import re
import unittest

import directory_customer as dc
import portal as P
import rep_files
import rep_portal as R
from test_portal import Outbox, signin

ADMIN = "owner@example.test"
DIRECTORY = [
    ["Company Name", "Contact First Name", "Contact Last Name", "Contact Email Address", "City", "State", "Phone Number",
     "Sales Rep"],
    ["Greenville Country Club", "Gina", "Green", "gina@greenvillecc.test", "Greenville", "SC", "8645550100", "Rep One"],
    ["Carmel Country Club", "Cal", "Carmel", "cal@carmelcc.test", "Charlotte", "NC", "", "Rep One"],
    ["Lake Lanier Islands", "Lee", "Lake", "lee@lakelanier.test", "Buford", "GA", "", "Rep Two"],
    ["Peachtree Golf Club", "Pat", "Peach", "pat@peachtree.test", "Atlanta", "GA", "", ""],
]
ORDERS = [
    ["Order #", "Date", "Company Name", "Design", "Product", "Quantity", "Price", "Stage", "Due Date", "Ship Date",
     "Shipped", "Sales Rep"],
    ["1654", "10/27/2026", "Greenville Country Club", "Landscape Driver", "Driver Full", "12", "55", "COMPLETE", "12/08/2026",
     "12/01/2026", "12", "Rep One"],
    ["1664", "10/27/2026", "Greenville Country Club", "Camo Driver", "Driver Full", "12", "55", "CUT", "02/15/2027", "", "",
     "Rep One"],
    ["1665", "10/27/2026", "Greenville Country Club", "Camo Fairway", "Fairway Full", "12", "55", "ORDERED", "02/15/2027", "", "",
     ""],
    ["1762", "11/24/2026", "Carmel Country Club", "Carmel VP", "Valuables Pouch", "12", "53", "SEWING", "01/05/2027", "", "",
     "Rep One"],
    ["974", "06/02/2026", "Lake Lanier Islands", "Legacy Blade", "Blade", "6", "44", "EMBROIDERY", "07/14/2026", "", "",
     "Rep Two"],
    ["1800", "12/01/2026", "Peachtree Golf Club", "Stripe Driver", "Driver Full", "12", "55", "ORDERED", "01/20/2027", "", "", ""],
]
REPS = [{"name": "Rep One", "email": "rep.one@reps.test"}, {"name": "Rep Two", "email": "rep.two@reps.test"}]


class FakeFiles:
    def __init__(self):
        self.staged, self.moved, self.drafts, self.folders = {}, [], {}, {}

    def stage(self, name, mime, data, rep=""):
        fid = f"f{len(self.staged) + 1}"
        self.staged[fid] = (data, mime, name)
        return {"id": fid}

    def club_folder(self, club):
        f = self.folders.setdefault(club, {"id": f"folder-{len(self.folders) + 1}", "name": club, "created": True,
                                           "url": "https://drive.test/folder"})
        return f

    def move(self, file_id, folder_id, name):
        self.moved.append((file_id, folder_id, name))

    def read(self, file_id):
        return self.staged[file_id]

    def studio_png(self, file_id):
        return rep_files.to_picture(self.staged[file_id][0], self.staged[file_id][2])

    def put_draft(self, draft_id, name, text, upd):
        self.drafts[draft_id] = (name, text)


def make():
    out = Outbox()
    dir_writes = []

    def set_rep(company, rep, overwrite=False):
        for row in DIRECTORY[1:]:
            if row[0] == company and (overwrite or not row[7]):
                dir_writes.append((company, rep))
                return True
        return False

    p = P.Portal(P.MemoryStore(), "test-secret", "https://jrclientportal.com", "https://app.test/portal-admin",
                 "https://api.test", ADMIN, send=out, read_directory=lambda: [list(r) for r in DIRECTORY],
                 read_orders=lambda *a: ORDERS)
    files = FakeFiles()
    p.reps = R.RepDesk(p, read_reps=lambda: REPS, files=files, set_directory_rep=set_rep,
                       commissions=lambda rep: {"current": [], "archive": [], "totals": {"rep": rep}})
    p.files, p.dir_writes = files, dir_writes
    return p, out


PNG = b"\x89PNG\r\n\x1a\n fake"


class RepPortalTests(unittest.TestCase):
    def test_rep_signs_in_to_their_own_pages(self):
        p, out = make()
        m, me = signin(p, out, "Rep.One@reps.test")
        self.assertEqual(me["step"], "rep")
        self.assertEqual(me["rep"]["name"], "Rep One")
        self.assertIsNone(me["club"])
        # a club person can't open the rep pages
        c, _ = signin(p, out, "someone@club.test")
        with self.assertRaises(P.PortalError) as e:
            p.reps.customers(c)
        self.assertEqual(e.exception.status, 403)

    def test_customers_and_open_orders_are_only_theirs(self):
        p, out = make()
        m, _ = signin(p, out, "rep.one@reps.test")
        names = [c["name"] for c in p.reps.customers(m)]
        self.assertEqual(names, ["Carmel Country Club", "Greenville Country Club"])
        g = next(c for c in p.reps.customers(m) if c["name"].startswith("Greenville"))
        self.assertEqual((g["orders"], g["openOrders"], g["contact"], g["city"]), (3, 2, "Gina Green", "Greenville"))
        self.assertEqual(g["salesAllTime"], 36 * 55)
        orders = p.reps.orders(m)["open"]
        self.assertEqual({o["number"] for o in orders}, {"1664", "1665", "1762"})   # shipped and other reps' left out
        o = next(o for o in orders if o["number"] == "1762")
        self.assertEqual((o["stage"], o["step"], o["steps"][o["step"]]), ("Sewing", 3, "Sewing"))
        two, _ = signin(p, out, "rep.two@reps.test")
        self.assertEqual([o["number"] for o in p.reps.orders(two)["open"]], ["974"])

    def test_design_request_makes_folder_session_and_emails_justin(self):
        p, out = make()
        m, _ = signin(p, out, "rep.one@reps.test")
        up = p.reps.upload(m, "crest.ai", "application/postscript", b"%PDF-1.4 fake")
        self.assertEqual(up["kind"], "logo")
        pic = p.reps.upload(m, "IMG_2041.jpg", "image/jpeg", b"\xff\xd8\xff photo")
        self.assertEqual(pic["kind"], "picture")
        body = {"firstName": "Bea", "lastName": "Buyer", "email": "bea@newclub.test", "club": "Brand New Golf Club",
                "city": "Austin", "state": "tx", "products": ["Driver", "Printed Towel", "Bogus"], "quantity": "about 48",
                "neededBy": "member-guest in May", "colors": "navy and gold", "notes": "Loves the camo.",
                "files": [up, pic]}
        r = p.reps.submit(m, body)
        self.assertFalse(r["merged"])
        self.assertEqual(r["request"]["products"], ["Driver", "Printed Towel"])
        names = [x[2] for x in p.files.moved]
        self.assertEqual(names, ["Logo - crest.ai", "Reference - IMG_2041.jpg"])
        draft_id, (dname, text) = next(iter(p.files.drafts.items()))
        self.assertEqual(dname, "Brand New Golf Club")
        self.assertIn('"rep": "Rep One"', text)
        self.assertIn('"logos": [{"id": "f1"', text)
        mail = out.last_to(ADMIN)
        self.assertIn("New design request from Rep One", mail["subject"])
        self.assertIn("?request=", mail["text"])
        # the rep sees it on their Designs page
        self.assertEqual(p.reps.designs(m)["requests"][0]["club"], "Brand New Golf Club")
        # a second request for the same club adds to the first one
        r2 = p.reps.submit(m, {**body, "products": ["Mallet"], "notes": "Also mallets.", "files": []})
        self.assertTrue(r2["merged"])
        self.assertEqual(r2["request"]["products"], ["Driver", "Printed Towel", "Mallet"])
        self.assertEqual(len(p.reps.admin_requests()), 1)
        # Justin opens it: the club is set up with the buyer on it and the rep
        rid = r["request"]["id"]
        got = p.reps.start(rid, "r1")
        club = p.s.get("portal_clubs", id=got["club"]["id"])
        self.assertEqual(got["rep"], "Rep One")
        self.assertEqual([x["email"] for x in p._club_people(club)], ["bea@newclub.test"])
        self.assertIn("Brand New Golf Club", [c["name"] for c in p.reps.customers(m)])
        # the Studio file for the logo
        data, mime, _ = p.reps.rep_file("f2", studio=True)
        self.assertEqual(mime, "image/jpeg")
        with self.assertRaises(P.PortalError):
            p.reps.rep_file("not-a-request-file", studio=True)
        # saved from the Studio: the request becomes that design
        p.reps.studio_saved("Brand New Golf Club", "Rep One", "D2100", rid)
        self.assertEqual(p.reps.designs(m)["requests"], [])

    def test_request_checks(self):
        p, out = make()
        m, _ = signin(p, out, "rep.one@reps.test")
        with self.assertRaises(P.PortalError):
            p.reps.submit(m, {"firstName": "A", "lastName": "B", "email": "a@b.test", "club": "X Club", "city": "Austin",
                              "state": "TX", "products": []})
        with self.assertRaises(P.PortalError):
            p.reps.submit(m, {"firstName": "A", "lastName": "B", "email": "a@b.test", "club": "X Club", "city": "Austin",
                              "state": "TX", "products": ["Driver"], "files": [{"id": "forged", "name": "x.png"}]})
        two, _ = signin(p, out, "rep.two@reps.test")
        up = p.reps.upload(m, "crest.png", "image/png", PNG)
        with self.assertRaises(P.PortalError):   # another rep's upload doesn't work in my request
            p.reps.submit(two, {"firstName": "A", "lastName": "B", "email": "a@b.test", "club": "X Club", "city": "Austin",
                                "state": "TX", "products": ["Driver"], "files": [up]})

    def test_existing_customer_keeps_its_rep(self):
        p, out = make()
        two, _ = signin(p, out, "rep.two@reps.test")
        r = p.reps.submit(two, {"firstName": "Gina", "lastName": "Green", "email": "gina@greenvillecc.test",
                                "club": "Greenville CC", "city": "Greenville", "state": "SC", "products": ["Driver"]})
        self.assertEqual(r["request"]["club"], "Greenville Country Club")
        text = out.last_to(ADMIN)["text"]
        self.assertIn("rep: Rep One", text)
        self.assertIn("Rep Two won't be put on it", text)
        p.reps.start(r["request"]["id"])
        self.assertEqual(p.reps.club_rep(name="Greenville Country Club")["rep"], "Rep One")

    def test_rep_is_ccd_on_design_emails(self):
        p, out = make()
        club = p.studio_company_sent("Greenville Country Club")
        p.admin_add_person(club["id"], "Gina", "Green", "gina@greenvillecc.test")
        people = p._club_people(club)
        sent = []

        def send(to, subject, html_body, text, cc=None):
            sent.append((to, cc))
            return True
        p.send = send
        r = p.notify_designs(club["id"], "D2001", "new", [people[0]["id"]])
        self.assertEqual(sent, [("gina@greenvillecc.test", "rep.one@reps.test")])
        self.assertIn("rep.one@reps.test (CC)", r["sent"])
        # a club with no rep: no CC
        lone = p.studio_company_sent("Peachtree Golf Club")
        p.admin_add_person(lone["id"], "Pat", "Peach", "pat@peachtree.test")
        sent.clear()
        p.notify_designs(lone["id"], "D2002", "new", [p._club_people(lone)[0]["id"]])
        self.assertEqual(sent, [("pat@peachtree.test", None)])

    def test_studio_rep_pick_goes_to_the_directory(self):
        p, out = make()
        p.reps.studio_saved("Peachtree Golf Club", "Rep Two", "D2003")
        self.assertIn(("Peachtree Golf Club", "Rep Two"), p.dir_writes)
        # a club only in the portal keeps its rep there
        p.reps.studio_saved("Shiny New Club", "Rep Two", "D2004")
        self.assertEqual(p.reps.club_rep(name="Shiny New Club")["rep"], "Rep Two")


class DirectoryRepFieldTests(unittest.TestCase):
    def test_rep_only_written_when_sent(self):
        fields = dc.normalize_update_fields({"contactFirstName": "A"})
        self.assertNotIn("salesRep", fields)
        fields = dc.normalize_update_fields({"contactFirstName": "A", "salesRep": "Rep One"})
        self.assertEqual(dc.header_writes_from_fields(fields, ["Company Name", "Sales Rep"])["Sales Rep"], "Rep One")
        self.assertEqual(dc.form_from_row({"Company Name": "X", "Sales Rep": "Rep Two"})["salesRep"], "Rep Two")


class PictureTests(unittest.TestCase):
    def test_pictures_pass_and_unknown_is_none(self):
        self.assertEqual(rep_files.to_picture(PNG), PNG)
        self.assertIsNone(rep_files.to_picture(b"not a picture at all"))
        svg = b'<svg xmlns="http://www.w3.org/2000/svg"></svg>'
        self.assertEqual(rep_files.to_picture(svg), svg)


if __name__ == "__main__":
    unittest.main()


class RepCommissionTests(unittest.TestCase):
    def test_owed_coming_and_paid(self):
        import sales_commission as sc
        prod = [
            {"Order #": "974", "Date": "06/02/2026", "Company Name": "Lake", "Design": "A", "Product": "Blade", "Quantity": "6",
             "Price": "44", "Stage": "COMPLETE", "Sales Rep": "Rep Two"},
            {"Order #": "975", "Date": "06/02/2026", "Company Name": "Lake", "Design": "B", "Product": "Mallet", "Quantity": "6",
             "Price": "44", "Stage": "COMPLETE", "Sales Rep": "Rep Two"},
            {"Order #": "990", "Date": "07/01/2026", "Company Name": "Lake", "Design": "C", "Product": "Driver Full", "Quantity": "12",
             "Price": "55", "Stage": "COMPLETE", "Sales Rep": "Rep Two"},
            {"Order #": "999", "Date": "11/01/2026", "Company Name": "Lake", "Design": "D", "Product": "Blade", "Quantity": "12",
             "Price": "50", "Stage": "SEWING", "Sales Rep": "Rep Two"},
            {"Order #": "1000", "Date": "11/01/2026", "Company Name": "Other", "Design": "E", "Product": "Blade", "Quantity": "12",
             "Price": "50", "Stage": "SEWING", "Sales Rep": "Rep One"},
        ]
        ledger = [sc.LEDGER_HEADERS,
                  ["1064", "141", "974, 975", "", "528", "12", "63.36", "Y", "08/18/2026", "08/31/2026", "Y", "09/22/2026", ""],
                  ["1070", "150", "990", "", "660", "12", "79.20", "Y", "09/18/2026", "09/30/2026", "N", "", ""]]
        r = sc.rep_commission_rows(prod, ledger, "Rep Two", 0.12)
        self.assertEqual([x["state"] for x in r["current"]], ["owed", "open"])
        self.assertEqual(r["archive"][0]["paidDate"], "2026-09-22")
        self.assertEqual(r["archive"][0]["pieces"], 12)
        self.assertEqual(r["totals"]["owed"], 79.2)
        self.assertEqual(r["totals"]["coming"], 72.0)
        self.assertEqual(r["totals"]["paidAllTime"], 63.36)


class RateTests(unittest.TestCase):
    def test_ten_percent_and_unpaid_rows_restated(self):
        import sales_commission as sc
        self.assertEqual(sc._commission_rate(), 0.10)
        vals = [sc.LEDGER_HEADERS,
                ["1", "141", "974", "", "528", "12", "63.36", "Y", "", "", "Y", "09/22/2026", ""],
                ["2", "150", "990", "", "660", "12", "79.20", "Y", "", "", "N", "", ""],
                ["3", "151", "991", "", "100", "10", "10", "N", "", "", "", "", ""]]
        sent = []

        class V:
            def batchUpdate(self, spreadsheetId, body):
                sent.extend(body["data"])
                return self

            def execute(self):
                return {}

        class Svc:
            def spreadsheets(self):
                return self

            def values(self):
                return V()
        orig = sc.read_ledger_all
        sc.read_ledger_all = lambda s, i: (sc.LEDGER_HEADERS, vals)
        try:
            r = sc.restate_unpaid_ledger_rate(Svc(), "x")
        finally:
            sc.read_ledger_all = orig
        self.assertEqual(r["updated"], 1)
        self.assertEqual(sent, [{"range": "Commission Ledger!F3:G3", "values": [[10.0, 66.0]]}])
