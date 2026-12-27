import base64
import datetime as dt
import re
import unittest

import portal as P


class Outbox:
    def __init__(self):
        self.sent = []

    def __call__(self, to, subject, html_body, text, cc=None):
        self.sent.append({"to": to, "subject": subject, "html": html_body, "text": text, "cc": cc})
        return True

    def last_to(self, to):
        return [m for m in self.sent if m["to"] == to.strip().lower()][-1]

    def code_for(self, to):
        return re.search(r"code\D*(\d{6})", self.last_to(to)["text"]).group(1)

    def token_for(self, to):
        return re.search(r"verify\?t=([\w-]+)", self.last_to(to)["text"]).group(1)


ADMIN = "owner@example.test"
DIRECTORY = [
    ["Company Name", "City", "State", "Contact Email Address"],
    ["Peachtree Golf Club", "Atlanta", "GA", "x@example.test"],
    ["River Club", "Suwanee", "GA", ""],
]
PNG = "data:image/png;base64," + base64.b64encode(b"\x89PNG fake logo").decode()


def make(directory=DIRECTORY):
    out = Outbox()
    submitted = []
    p = P.Portal(P.MemoryStore(), "test-secret", "https://jrclientportal.com", "https://app.test/portal-admin",
                 "https://api.test", ADMIN, send=out, read_directory=lambda: directory,
                 submit_account=submitted.append)
    p.submitted = submitted
    return p, out


PROFILE = {"firstName": "Pat", "lastName": "Lee", "role": "Director of Golf", "phone": "(404) 555-0101",
           "acceptTerms": True}
ACCOUNT = {"shipAddr1": "1 Fairway Dr", "city": "Suwanee", "state": "GA", "zip": "30024",
           "shipEmail": "ship@successiongolf.com", "shipPhone": "4045550111", "billingSame": "yes",
           "billPhone": "4045550112", "billEmail1": "ap@successiongolf.com", "paymentPreference": "bank",
           "notTaxExempt": True}
CLUB = {"name": "Succession Golf Club", "city": "Suwanee", "state": "GA", "clubType": "Private", "holes": "18",
        "interests": ["Driver", "Wine Tote", "Nope"], "account": ACCOUNT, "logos": [{"name": "crest.png", "type": "image/png", "data": PNG}]}


def signin(p, out, email, by_code=False):
    p._throttle.clear()
    p.start_signin(email)
    if by_code:
        r = p.verify(email=email, code=out.code_for(email))
    else:
        r = p.verify(token=out.token_for(email))
    return p.member_from_session(r["session"]), r["me"]


def fresh(p, mid):
    return p.s.get("portal_members", id=mid)


def approve_open(p, kind):
    a = next(a for a in p.inbox() if a["kind"] == kind)
    return p.decide(a["id"], "approve")


class PortalTests(unittest.TestCase):
    def founder_club(self, p, out, email="pat@successiongolf.com", club=CLUB):
        m, me = signin(p, out, email)
        self.assertEqual(me["step"], "profile")
        me = p.save_profile(m, PROFILE)
        self.assertEqual(me["step"], "club")
        me = p.claim_club(fresh(p, m["id"]), club)
        self.assertEqual(me["step"], "pending")
        approve_open(p, "new_club")
        m = fresh(p, m["id"])
        self.assertEqual(p.me(m)["step"], "dashboard")
        return m

    def test_signin_link_and_code(self):
        p, out = make()
        m, _ = signin(p, out, "Pat@SuccessionGolf.com ")
        self.assertEqual(m["email"], "pat@successiongolf.com")
        m2, _ = signin(p, out, "pat@successiongolf.com", by_code=True)
        self.assertEqual(m["id"], m2["id"])

    def test_link_single_use_and_expiry(self):
        p, out = make()
        p.start_signin("a@b.com")
        t = out.token_for("a@b.com")
        p.verify(token=t)
        with self.assertRaises(P.PortalError):
            p.verify(token=t)
        p._throttle.clear()
        p.start_signin("a@b.com")
        row = p.s.find("portal_login_codes", email="a@b.com")[-1]
        p.s.update("portal_login_codes", row["id"], {"expires_at": P.iso(P.now() - dt.timedelta(minutes=1))})
        with self.assertRaises(P.PortalError):
            p.verify(token=out.token_for("a@b.com"))

    def test_wrong_code_locks_after_five(self):
        p, out = make()
        p.start_signin("a@b.com")
        wrong = "000000" if out.code_for("a@b.com") != "000000" else "111111"
        for _ in range(5):
            with self.assertRaises(P.PortalError):
                p.verify(email="a@b.com", code=wrong)
        with self.assertRaises(P.PortalError) as e:
            p.verify(email="a@b.com", code=out.code_for("a@b.com"))
        self.assertEqual(e.exception.status, 429)

    def test_session_lasts_a_week(self):
        p, out = make()
        m, _ = signin(p, out, "a@b.com")
        sess = p.session_for(m)
        self.assertEqual(P.SESSION_DAYS, 7)
        real = P.time.time
        try:
            P.time.time = lambda: real() + 8 * 86400
            with self.assertRaises(P.PortalError) as e:
                p.member_from_session(sess)
            self.assertEqual(e.exception.status, 401)
        finally:
            P.time.time = real

    def test_no_texting_option(self):
        p, out = make()
        m, me = signin(p, out, "a@b.com")
        self.assertNotIn("notify", me["options"])
        self.assertFalse(hasattr(P, "NOTIFY"))

    def test_emails_are_branded_and_dash_free(self):
        p, out = make()
        p.start_signin("a@b.com")
        mail = out.last_to("a@b.com")
        # the sign in email is a plain note (club filters drop branded "sign in" emails); no code in the subject
        self.assertNotIn("jr-logo-white-128.png", mail["html"])
        self.assertIn("Client Portal", mail["html"])
        self.assertNotRegex(mail["subject"], r"\d{6}")
        for s in out.sent:
            self.assertNotIn("—", s["html"] + s["text"] + s["subject"])

    def test_profile_requires_terms_and_phone(self):
        p, out = make()
        m, _ = signin(p, out, "a@b.com")
        with self.assertRaises(P.PortalError):
            p.save_profile(m, {**PROFILE, "acceptTerms": False})
        with self.assertRaises(P.PortalError):
            p.save_profile(m, {**PROFILE, "phone": "123"})

    def test_new_club_sends_account_to_directory_form_and_saves_logo(self):
        p, out = make()
        m = self.founder_club(p, out)
        club = p.s.get("portal_clubs", id=m["club_id"])
        self.assertEqual(club["interests"], ["Driver", "Wine Tote"])
        self.assertEqual(len(club["logos"]), 1)
        self.assertEqual(p.submitted[0]["company"], "Succession Golf Club")
        self.assertEqual(p.submitted[0]["paymentPreference"], "bank")
        self.assertEqual(p.submitted[0]["notTaxExemptConfirmed"], "yes")
        me = p.me(m)
        logo = me["club"]["logos"][0]
        t = logo["url"].split("t=")[1]
        content, mime = p.logo_file(club["id"], logo["id"], t)
        self.assertEqual(mime, "image/png")
        with self.assertRaises(P.PortalError):
            p.logo_file(club["id"], logo["id"], "bad")

    def test_account_details_required_unless_club_has_account(self):
        p, out = make()
        m, _ = signin(p, out, "a@newclub.com")
        p.save_profile(m, PROFILE)
        with self.assertRaises(P.PortalError):
            p.claim_club(fresh(p, m["id"]), {**CLUB, "name": "New Club", "account": {**ACCOUNT, "billEmail1": ""}})
        with self.assertRaises(P.PortalError):
            p.claim_club(fresh(p, m["id"]), {**CLUB, "name": "New Club", "account": {**ACCOUNT, "notTaxExempt": False}})
        me = p.claim_club(fresh(p, m["id"]), {"name": "New Club", "city": "Macon", "state": "GA", "hasAccount": True})
        self.assertEqual(me["step"], "pending")
        self.assertEqual(p.submitted, [])

    def test_client_list_stays_private(self):
        """Claiming a known club and an unknown one look exactly the same to the customer."""
        p, out = make()
        self.founder_club(p, out)  # Succession is an approved portal club
        a, _ = signin(p, out, "guess1@gmail.com")
        p.save_profile(a, PROFILE)
        me_known = p.claim_club(fresh(p, a["id"]), {"name": "Succession GC", "city": "Suwanee", "state": "GA", "hasAccount": True})
        b, _ = signin(p, out, "guess2@gmail.com")
        p.save_profile(b, PROFILE)
        me_unknown = p.claim_club(fresh(p, b["id"]), {"name": "Nowhere Golf Club", "city": "Nome", "state": "AK", "hasAccount": True})
        for me in (me_known, me_unknown):
            self.assertEqual(me["step"], "pending")
            self.assertIsNone(me["club"])
        self.assertEqual(set(me_known.keys()), set(me_unknown.keys()))
        self.assertEqual(me_known["pendingClubName"], "Succession GC")  # their own words come back, nothing more
        self.assertEqual(me_unknown["pendingClubName"], "Nowhere Golf Club")
        self.assertFalse(hasattr(p, "find_clubs"))

    def test_claim_matches_existing_portal_club_for_justin(self):
        p, out = make()
        self.founder_club(p, out)
        m, _ = signin(p, out, "pro@gmail.com")
        p.save_profile(m, PROFILE)
        p.claim_club(fresh(p, m["id"]), {"name": "the succession golf club", "city": "Suwanee", "state": "GA", "hasAccount": True})
        a = next(a for a in p.inbox() if a["kind"] == "join_request")
        self.assertEqual(a["club"]["name"], "Succession Golf Club")
        p.decide(a["id"], "approve")
        self.assertEqual(p.me(fresh(p, m["id"]))["step"], "dashboard")

    def test_new_club_flags_directory_match(self):
        p, out = make()
        m, _ = signin(p, out, "dana@peachtreegc.org")
        p.save_profile(m, PROFILE)
        p.claim_club(fresh(p, m["id"]), {"name": "Peachtree G.C.", "city": "Atlanta", "state": "GA", "hasAccount": True})
        a = next(a for a in p.inbox() if a["kind"] == "new_club")
        self.assertEqual(a["payload"]["directoryMatch"]["company"], "Peachtree Golf Club")
        mail = [s for s in out.sent if s["to"] == ADMIN and "New club" in s["subject"]][-1]
        self.assertIn("In your Directory", mail["html"])

    def test_second_person_from_pending_club_waits_with_it(self):
        p, out = make()
        a, _ = signin(p, out, "a@gmail.com")
        p.save_profile(a, PROFILE)
        p.claim_club(fresh(p, a["id"]), {"name": "Lake Club", "city": "Athens", "state": "GA", "hasAccount": True})
        b, _ = signin(p, out, "b@gmail.com")
        p.save_profile(b, {**PROFILE, "role": "Assistant Pro"})
        p.claim_club(fresh(p, b["id"]), {"name": "Lake Club", "city": "Athens", "state": "GA", "hasAccount": True})
        self.assertEqual(len([c for c in p.s.find("portal_clubs")]), 1)
        approve_open(p, "new_club")
        for mid in (a["id"], b["id"]):
            self.assertEqual(p.me(fresh(p, mid))["step"], "dashboard")

    def test_staff_with_club_email_join_automatically(self):
        p, out = make()
        self.founder_club(p, out)
        m, _ = signin(p, out, "asst@successiongolf.com")
        self.assertEqual(m["status"], "active")
        me = p.save_profile(m, {**PROFILE, "firstName": "Sam", "role": "Assistant Pro"})
        self.assertEqual(me["step"], "dashboard")

    def test_anyone_can_invite_outside_email_needs_justin(self):
        p, out = make()
        self.founder_club(p, out)
        asst, _ = signin(p, out, "asst@successiongolf.com")
        p.save_profile(asst, {**PROFILE, "role": "Assistant Pro"})
        r = p.invite(fresh(p, asst["id"]), "buddy@gmail.com")
        self.assertTrue(r["needsApproval"])
        m, me = signin(p, out, "buddy@gmail.com")
        p.save_profile(fresh(p, m["id"]), {**PROFILE, "role": "Assistant Pro"})
        self.assertEqual(p.me(fresh(p, m["id"]))["step"], "pending")
        approve_open(p, "outside_invite")
        self.assertEqual(p.me(fresh(p, m["id"]))["step"], "dashboard")

    def test_competitor_invite_declined(self):
        p, out = make()
        director = self.founder_club(p, out)
        p.invite(director, "mike@competitor.com")
        a = next(a for a in p.inbox() if a["kind"] == "outside_invite")
        p.decide(a["id"], "decline")
        m, me = signin(p, out, "mike@competitor.com")
        self.assertIn(me["step"], ("profile", "club"))
        self.assertIsNone(m.get("club_id"))

    def test_assistant_cannot_remove_when_a_manager_exists(self):
        p, out = make()
        director = self.founder_club(p, out)
        asst, _ = signin(p, out, "asst@successiongolf.com")
        p.save_profile(asst, {**PROFILE, "role": "Assistant Pro"})
        with self.assertRaises(P.PortalError):
            p.remove(fresh(p, asst["id"]), director["id"])

    def test_assistant_only_club_can_manage(self):
        p, out = make()
        m, _ = signin(p, out, "asst@lakeclub.com")
        p.save_profile(m, {**PROFILE, "role": "Assistant Pro"})
        p.claim_club(fresh(p, m["id"]), {"name": "Lake Club", "city": "Athens", "state": "GA", "hasAccount": True})
        approve_open(p, "new_club")
        self.assertTrue(p.me(fresh(p, m["id"]))["canManage"])

    def test_removed_member_loses_access(self):
        p, out = make()
        director = self.founder_club(p, out)
        asst, _ = signin(p, out, "asst@successiongolf.com")
        p.save_profile(asst, {**PROFILE, "role": "Assistant Pro"})
        sess = p.session_for(fresh(p, asst["id"]))
        p.remove(director, asst["id"])
        with self.assertRaises(P.PortalError) as e:
            p.member_from_session(sess)
        self.assertEqual(e.exception.status, 401)

    def test_logos_add_and_pick_primary(self):
        p, out = make()
        m = self.founder_club(p, out)
        me = p.add_logo(m, {"name": "script.png", "type": "image/png", "data": PNG})
        ids = [l["id"] for l in me["club"]["logos"]]
        self.assertEqual(len(ids), 2)
        self.assertEqual(me["club"]["primaryLogo"], ids[0])
        me = p.set_primary_logo(m, ids[1])
        self.assertEqual(me["club"]["primaryLogo"], ids[1])
        with self.assertRaises(P.PortalError):
            p.add_logo(m, {"name": "x.exe", "type": "application/x-msdownload", "data": PNG})

    def test_joe_schmo_moves_clubs(self):
        p, out = make()
        joe, _ = signin(p, out, "joe@gmail.com")
        p.save_profile(joe, {**PROFILE, "firstName": "Joe", "lastName": "Schmo", "phone": "4045550199"})
        p.claim_club(fresh(p, joe["id"]), {"name": "Peachtree Golf Club", "city": "Atlanta", "state": "GA", "hasAccount": True})
        approve_open(p, "new_club")
        p._remove_member(fresh(p, joe["id"]))
        joe2, me = signin(p, out, "joe@gmail.com")
        self.assertNotEqual(joe2["id"], joe["id"])
        p.save_profile(joe2, {**PROFILE, "firstName": "Joe", "lastName": "Schmo", "phone": "4045550199"})
        p.claim_club(fresh(p, joe2["id"]), {"name": "Joe Schmo Golf Club", "city": "Macon", "state": "GA", "hasAccount": True})
        moves = [a for a in p.inbox() if a["kind"] == "moved"]
        self.assertEqual(len(moves), 1)
        self.assertEqual(moves[0]["payload"]["fromClub"], "Peachtree Golf Club")

    def test_inactive_sweep(self):
        p, out = make()
        director = self.founder_club(p, out)
        old = P.iso(P.now() - dt.timedelta(days=200))
        p.s.update("portal_members", director["id"], {"last_seen_at": old, "last_login_at": old})
        self.assertEqual(p.sweep_inactive(), 1)
        self.assertEqual(p.sweep_inactive(), 0)
        a = next(a for a in p.inbox() if a["kind"] == "inactive")
        p.decide(a["id"], "remove")
        self.assertEqual(fresh(p, director["id"])["status"], "removed")

    def test_email_decision_link(self):
        p, out = make()
        m, _ = signin(p, out, "pat@successiongolf.com")
        p.save_profile(m, PROFILE)
        p.claim_club(fresh(p, m["id"]), CLUB)
        html_body = [s for s in out.sent if s["to"] == ADMIN and "New club" in s["subject"]][-1]["html"]
        token = re.search(r"/portal-decide/([^\"]+)\" [^>]*>(?:<span[^>]*>)?Approve club", html_body).group(1)
        self.assertEqual(p.decide_from_link(token)["action"], "approve")
        self.assertTrue(p.decide_from_link(token)["already"])
        with self.assertRaises(P.PortalError):
            p.decide_from_link(token + "x")

    def test_club_details_edit_syncs_everywhere(self):
        p, out = make()
        calls = []
        p.sync_customer = lambda company, changes: (calls.append((company, changes)) or True,
                                                    {"quickbooks": {"updated": True}})
        m = self.founder_club(p, out)
        p.update_club(m, {"account": {"billEmail1": "new-ap@successiongolf.com", "shipPhone": "(404) 555-0199"}})
        self.assertEqual(calls[0][0], "Succession Golf Club")
        self.assertEqual(calls[0][1], {"billingEmail1": "new-ap@successiongolf.com", "shippingPhone": "4045550199"})
        mail = [s for s in out.sent if s["to"] == ADMIN and "updated their account" in s["subject"]][-1]
        self.assertIn("QuickBooks", mail["html"])

    def test_directory_match_links_club_on_approval(self):
        p, out = make()
        m, _ = signin(p, out, "dana@peachtreegc.org")
        p.save_profile(m, PROFILE)
        p.claim_club(fresh(p, m["id"]), {"name": "Peachtree G.C.", "city": "Atlanta", "state": "GA", "hasAccount": True})
        approve_open(p, "new_club")
        club = p.s.get("portal_clubs", id=fresh(p, m["id"])["club_id"])
        self.assertEqual(club["directory_company"], "Peachtree Golf Club")

    def test_designs_from_the_studio(self):
        p, out = make()

        class FakeStudio:
            rows = [
                {"number": "D1042", "club": "Succession GC", "count": 3, "updated": "2026-11-30T10:00:00Z",
                 "sessionId": "s1", "thumbId": "t1", "proofId": "p1", "orders": {}},
                {"number": "D1050", "club": "Peachtree Golf Club", "count": 2, "updated": "2026-11-30T11:00:00Z",
                 "sessionId": "s2", "thumbId": "t2", "proofId": "p2", "orders": {}},
            ]

            def sessions(self):
                return self.rows

            def download(self, fid):
                return b"%PDF fake" if fid.startswith("p") else b"\xff\xd8\xff fake"

        p.studio = FakeStudio()
        m = self.founder_club(p, out)
        ds = p.designs(m)
        self.assertEqual([d["number"] for d in ds], ["D1042"])   # only their own club's designs
        self.assertEqual(ds[0]["status"], "waiting")
        club = p.s.get("portal_clubs", id=m["club_id"])
        t = ds[0]["proofUrl"].split("t=")[1]
        content, mime, _ = p.design_file(club["id"], "D1042", "proof", t)
        self.assertEqual(mime, "application/pdf")
        with self.assertRaises(P.PortalError):   # a link for one design can't open another club's
            p.design_file(club["id"], "D1050", "proof", t)
        with self.assertRaises(P.PortalError):
            p.review_design(m, "D1042", "changes", "")
        ds = p.review_design(m, "D1042", "changes", "Make the logo bigger")
        self.assertEqual(ds[0]["status"], "changes")
        mail = [x for x in out.sent if x["to"] == ADMIN and "wants changes to D1042" in x["subject"]][-1]
        self.assertIn("Make the logo bigger", mail["html"])
        # Justin re-saves: a new version waits for approval, the old request stays in the history
        FakeStudio.rows[0] = {**FakeStudio.rows[0], "updated": "2026-11-30T12:00:00Z"}
        ds = p.designs(m)
        self.assertEqual(ds[0]["status"], "updated")
        self.assertEqual(ds[0]["earlierRequests"][0]["note"], "Make the logo bigger")
        ds = p.review_design(m, "D1042", "approve", "")
        self.assertEqual(ds[0]["status"], "approved")
        with self.assertRaises(P.PortalError):
            p.review_design(m, "D1050", "approve", "")   # not their design

    def test_import_existing_customers(self):
        directory = [
            ["Company Name", "Contact First Name", "Contact Last Name", "Contact Email Address", "Phone Number",
             "Street Address 1", "City", "State", "Zip Code", "Billing Email 1", "Payment preference", "Billing Same as Shipping"],
            ["Peachtree Golf Club", "Dana", "Brooks", "dana@peachtreegc.org", "4045550100", "1 Peachtree Way", "Atlanta", "GA", "30305",
             "ap@peachtreegc.org", "Pay with bank (ACH / wire)", "Yes"],
            ["Jane Smith", "Jane", "Smith", "jane@gmail.com", "", "", "", "", "", "", "", ""],
            ["River Club", "Al", "Ray", "", "", "", "Suwanee", "GA", "", "", "", ""],
            ["Succession Golf Club", "Pat", "Lee", "pat@successiongolf.com", "", "", "", "", "", "", "", ""],
            ["Shopify Orders", "", "", "web@jrco.us", "", "", "", "", "", "", "", ""],
            ["Black Creek Club", "Jordan", "Douglas", "Jdouglas@blackcreekclub.com, Sgoss@blackcreekclub.com", "", "", "", "", "",
             "Jdouglas@blackcreekclub.com,Sgoss@blackcreekclub.com", "", ""],
            ["Sean Cain", "Sean", "Cain", "scain@reynoldslakeoconee.com", "", "", "", "", "", "", "", ""],
            ["Georgia Southern Women's Team", "Mary", "Burke", "athbusinessoffice@georgiasouthern.edu, mburke@georgiasouthern.edu",
             "", "", "", "", "", "", "", ""],
            ["Wade Hampton Golf Club", "Eric", "Reeves", "pro@wadehamptongc.com,accounting@wadehamptongc.com", "", "", "", "", "", "", "", ""],
        ]
        orders = [["Order #", "Company Name", "Date"], ["101", "Peachtree Golf Club", "3/14/2026"], ["99", "Peachtree G.C.", "45000"]]
        p, out = make(directory)
        p.read_orders = lambda: orders
        self.founder_club(p, out)   # Succession already has an account
        cand = {c["company"]: c for c in p.import_candidates()}
        self.assertTrue(cand["Peachtree Golf Club"]["suggest"])
        self.assertEqual(cand["Peachtree Golf Club"]["lastOrder"], "2026-03-14")
        self.assertEqual(cand["Peachtree Golf Club"]["missing"], [])
        self.assertFalse(cand["Jane Smith"]["suggest"])          # a person, not a club
        self.assertFalse(cand["River Club"]["suggest"])          # no email
        self.assertFalse(cand["Succession Golf Club"]["suggest"])
        self.assertTrue(cand["Succession Golf Club"]["hasAccount"])
        self.assertFalse(cand["Shopify Orders"]["suggest"])
        # two emails in one Directory cell: first is the buyer, the other is a coworker
        self.assertTrue(cand["Black Creek Club"]["suggest"])
        self.assertEqual(cand["Black Creek Club"]["email"], "jdouglas@blackcreekclub.com")
        self.assertEqual(cand["Black Creek Club"]["others"], ["sgoss@blackcreekclub.com"])
        # a person's name as the company, but a club email address: a pro, not retail
        self.assertTrue(cand["Sean Cain"]["suggest"])
        self.assertTrue(P.Portal._name_fits("dh@anvilgolf.com", "Doug", "Hardman"))
        self.assertTrue(P.Portal._name_fits("cnk@aac1.org", "Christina", "Klejka"))
        self.assertFalse(P.Portal._name_fits("ccullison@biltmoreforestcc.com", "Jon", "Rector"))
        self.assertFalse(P.Portal._name_fits("golfshop@auduboncc.org", "Ryan", "McGinnis"))
        # the login goes to the person named, not the business office listed first
        gs = cand["Georgia Southern Women's Team"]
        self.assertEqual((gs["email"], gs["others"], gs["billingOnly"], gs["contactFits"]),
                         ("mburke@georgiasouthern.edu", [], ["athbusinessoffice@georgiasouthern.edu"], True))
        # pro@ is a shared inbox: the login, but Eric's name isn't put on it
        wh = cand["Wade Hampton Golf Club"]
        self.assertEqual((wh["email"], wh["billingOnly"], wh["contactFits"]),
                         ("pro@wadehamptongc.com", ["accounting@wadehamptongc.com"], False))
        # one personal address, checked by Justin: the name goes with it
        one = p._row_people({"Contact Email Address": "bbarron@big-cedar.com", "Contact First Name": "Brooke", "Contact Last Name": "Weaver"})
        self.assertTrue(one["named"])
        shop = p._row_people({"Contact Email Address": "golfshop@auduboncc.org", "Contact First Name": "Ryan", "Contact Last Name": "McGinnis"})
        self.assertFalse(shop["named"])
        p.import_customers(["Wade Hampton Golf Club"])
        whc = next(c for c in p.s.find("portal_clubs") if c["name"] == "Wade Hampton Golf Club")
        whm = p.s.find("portal_members", club_id=whc["id"])
        self.assertEqual([(m["email"], m.get("first_name")) for m in whm], [("pro@wadehamptongc.com", None)])
        r2 = p.import_customers(["Black Creek Club"])
        bc = next(c for c in p.s.find("portal_clubs") if c["name"] == "Black Creek Club")
        self.assertEqual(sorted(m["email"] for m in p.s.find("portal_members", club_id=bc["id"])),
                         ["jdouglas@blackcreekclub.com", "sgoss@blackcreekclub.com"])
        self.assertEqual(bc["account"]["billEmail2"], "sgoss@blackcreekclub.com")
        self.assertEqual(r2["created"][0]["others"], ["sgoss@blackcreekclub.com"])
        sent_before = len(out.sent)
        r = p.import_customers(["Peachtree Golf Club", "Succession Golf Club"])
        self.assertEqual([x["company"] for x in r["created"]], ["Peachtree Golf Club"])
        self.assertEqual(r["skipped"][0]["why"], "Already has a portal account")
        self.assertEqual(len(out.sent), sent_before)              # nothing is emailed by the import
        club = next(c for c in p.s.find("portal_clubs") if c["name"] == "Peachtree Golf Club")
        self.assertEqual(club["status"], "approved")
        self.assertEqual(club["account"]["paymentPreference"], "bank")
        self.assertEqual(club["directory_company"], "Peachtree Golf Club")
        # Dana signs in: straight to the 30 second "about you", then her dashboard
        m, me = signin(p, out, "dana@peachtreegc.org")
        self.assertEqual(me["step"], "profile")
        self.assertEqual(me["member"]["first_name"], "Dana")
        me = p.save_profile(fresh(p, m["id"]), {**PROFILE, "firstName": "Dana", "lastName": "Brooks", "role": "Head Pro"})
        self.assertEqual(me["step"], "dashboard")
        self.assertEqual(me["club"]["name"], "Peachtree Golf Club")
        # a coworker with the club email joins on their own
        m2, _ = signin(p, out, "asst@peachtreegc.org")
        self.assertEqual(fresh(p, m2["id"])["club_id"], club["id"])
        # importing twice doesn't duplicate
        self.assertEqual(p.import_customers(["Peachtree Golf Club"])["created"], [])

    def test_parse_dates(self):
        self.assertEqual(P._parse_date("11/30/2026"), "2026-11-30")
        self.assertEqual(P._parse_date("2026-11-30"), "2026-11-30")
        self.assertEqual(P._parse_date(46356), "2026-11-30")
        self.assertIsNone(P._parse_date("soon"))

    def test_name_matching(self):
        self.assertTrue(P.names_match("The Peachtree G.C.", "peachtree golf club"))
        self.assertTrue(P.names_match("Atlanta Athletic Club", "atlanta athletic club"))
        self.assertTrue(P.names_match("Druid Hills CC", "Druid Hills Country Club"))
        self.assertFalse(P.names_match("Peachtree Golf Club", "Peachtree City Golf Club"))


class FlaskRoutesTest(unittest.TestCase):
    def test_routes(self):
        from flask import Flask
        import os
        app = Flask(__name__)
        app.secret_key = "k"
        os.environ["PORTAL_SWEEP"] = "0"
        portal = P.register_routes(app, supabase=None, login_required=lambda f: f, read_directory=lambda: DIRECTORY)
        out = Outbox()
        portal.send = out
        submitted = []
        portal.submit_account = submitted.append
        c = app.test_client()
        self.assertEqual(c.post("/api/portal/auth/start", json={"email": "nope"}).status_code, 400)
        self.assertEqual(c.post("/api/portal/auth/start", json={"email": "pat@successiongolf.com"}).status_code, 200)
        r = c.post("/api/portal/auth/verify", json={"token": out.token_for("pat@successiongolf.com")}).get_json()
        h = {"Authorization": "Portal " + r["session"]}
        self.assertEqual(c.get("/api/portal/me").status_code, 401)
        self.assertNotIn("session", c.get("/api/portal/me", headers=h).get_json())
        self.assertEqual(c.get("/api/portal/clubs?q=succ", headers=h).status_code, 404)
        self.assertEqual(c.post("/api/portal/profile", json=PROFILE, headers=h).get_json()["me"]["step"], "club")
        self.assertEqual(c.post("/api/portal/club/claim", json=CLUB, headers=h).get_json()["me"]["step"], "pending")
        inbox = c.get("/api/portal/admin/inbox").get_json()["alerts"]
        c.post("/api/portal/admin/decide", json={"alertId": inbox[0]["id"], "action": "approve"})
        me = c.get("/api/portal/me", headers=h).get_json()["me"]
        self.assertEqual(me["step"], "dashboard")
        img = c.get(me["club"]["logos"][0]["url"].replace("https://machine-scheduler-backend.onrender.com", ""))
        self.assertEqual(img.status_code, 200)
        self.assertEqual(img.mimetype, "image/png")
        self.assertEqual(c.get("/portal-decide/garbage").status_code, 400)
        self.assertEqual(c.get("/api/portal/designs", headers=h).get_json()["designs"], [])
        self.assertEqual(c.post("/api/portal/designs/D1/review", json={"action": "approve"}, headers=h).status_code, 404)


if __name__ == "__main__":
    unittest.main()


class OrderTests(unittest.TestCase):
    founder_club = PortalTests.founder_club

    def test_orders_open_past_images_and_reorder(self):
        p, out = make()
        m = self.founder_club(p, out)
        club_name = p.me(m)["club"]["name"]
        values = [
            ["Order #", "Date", "Company Name", "Design", "Product", "Quantity", "Stage", "Due Date", "Ship Date", "Shipped", "Preview"],
            ["101", "3/1/2026", club_name, "Crest", "Driver", 24, "Complete", "3/20/2026", "3/18/2026", 24, ""],
            ["140", "11/2/2026", club_name, "Gator", "Mallet", 12, "Sewing", "12/1/2026", "", 0, ""],
            ["141", "11/3/2026", "Some Other Club", "Theirs", "Driver", 6, "Cut", "", "", 0, ""],
            ["102", "3/1/2026", club_name, "Crest Back", "Driver Back", 24, "Complete", "3/20/2026", "3/18/2026", 24, ""],
        ]
        formulas = [list(r) for r in values]
        # the real sheet: Preview builds its link from the Image column
        values[0].append("Image")
        for r in values[1:]:
            r.append("")
        values[1][11] = "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUvWxYz/view?usp=drivesdk"
        formulas = [list(r) for r in values]
        formulas[1][10] = '=IFNA(IMAGE("https://drive.google.com/uc?export=view&id=" & REGEXEXTRACT(L2, "file/d/([^/]+)")), "No preview")'
        formulas[2][10] = '=IMAGE("https://cdn.shopify.com/s/files/gator.png")'
        p.read_orders = lambda render="UNFORMATTED_VALUE": formulas if render == "FORMULA" else values

        class Studio:
            def image(self, fid):
                return (b"\x89PNG" + fid.encode(), "image/png")

            def download(self, fid):
                return b"\xff\xd8\xff" + fid.encode()

            def sessions(self):
                return []

            def order_3d(self):
                return {}
        p.studio = Studio()
        r = p.orders(fresh(p, m["id"]))
        self.assertEqual([o["number"] for o in r["open"]], ["140"])
        self.assertEqual([o["number"] for o in r["past"]], ["101"])
        self.assertEqual(r["past"][0]["shipDate"], "2026-03-18")
        for raw, label in (("Driver Full", "Driver"), ("Quilted Driver Front", "Quilted Driver"), ("Ow&Co Fairway Full", "Fairway"),
                           ("Barrell Driver", "Barrel Driver"), ("Yardagebook Holder", "Yardage Book Holder"),
                           ("Center Shafted Mallet", "Center Shafted Mallet"), ("Alignment Stick Cover Front", "Alignment Stick Cover")):
            self.assertEqual(P.Portal.product_label(raw), label)
        self.assertTrue(P.Portal.is_back("Quilted Driver Back"))
        self.assertFalse(P.Portal.is_back("Blade"))
        self.assertEqual(r["open"][0]["status"], "production")     # Sewing
        self.assertNotIn("dueDate", r["open"][0])                  # no promised ship dates
        # headcovers never show the sheet's flat; without a 3D picture there's no picture
        self.assertIsNone(r["open"][0]["imageUrl"])
        self.assertIsNone(r["past"][0]["imageUrl"])
        flats = p.admin_order_flats()
        self.assertEqual(sorted(f["number"] for f in flats), ["101"])        # the Drive flat; Shopify links can't be redrawn
        # once the Studio has made the 3D picture from the flat, that's what the club sees
        Studio.order_3d = lambda self: {"101": "3Dfileid"}
        r = p.orders(fresh(p, m["id"]))
        link = r["past"][0]["imageUrl"]
        club_id = p.me(fresh(p, m["id"]))["club"]["id"]
        content, mime = p.order_image(club_id, "101", link.split("t=", 1)[1].split("&")[0])
        self.assertIn(b"3Dfileid", content)
        # after its first view the picture is served from the public picture network, not this server
        self.assertTrue(p.orders(fresh(p, m["id"]))["past"][0]["imageUrl"].startswith("https://cdn.example/"))
        # a company with its own patterns sees its flats, never our 3D
        p.set_show_flats(club_id, True)
        r = p.orders(fresh(p, m["id"]))
        link = r["past"][0]["imageUrl"]
        self.assertIn("/api/portal/order-image/", link)
        content, _ = p.order_image(club_id, "101", link.split("t=", 1)[1].split("&")[0])
        self.assertIn(b"1AbCdEfGhIjKlMnOpQrStUvWxYz", content)      # the sheet's flat, not 3Dfileid
        self.assertEqual(p.admin_order_flats(), [])
        p.set_show_flats(club_id, False)
        # a towel has no 3D, so it keeps its picture
        self.assertTrue(P.Portal.HEADCOVER.search("Quilted Driver Front"))
        self.assertFalse(P.Portal.HEADCOVER.search("Printed Towel"))
        # nobody sees another club's orders
        self.assertNotIn("141", [o["number"] for o in r["open"] + r["past"]])
        # reorder goes to Justin, nothing to the customer
        sent = len(out.sent)
        p.reorder(fresh(p, m["id"]), "101", 36, "Same as last time")
        alert = [a for a in p.s.find("portal_alerts") if a["kind"] == "reorder"][0]
        self.assertEqual(alert["payload"]["quantity"], 36)
        self.assertEqual(alert["payload"]["lastQuantity"], 24)
        self.assertTrue(out.sent[sent:] and all(x["to"] == p.admin_email for x in out.sent[sent:]))
        with self.assertRaises(P.PortalError):
            p.reorder(fresh(p, m["id"]), "141", 5, "")


class PreviewTests(unittest.TestCase):
    founder_club = PortalTests.founder_club

    def test_preview_is_read_only_and_expires(self):
        p, out = make()
        m = self.founder_club(p, out)
        club_id = p.me(fresh(p, m["id"]))["club"]["id"]
        url = p.preview_link(club_id)
        token = url.split("#preview=", 1)[1]
        pm = p.member_from_session(token)
        me = p.me(pm)
        self.assertTrue(me["preview"])
        self.assertEqual(me["step"], "dashboard")
        self.assertEqual(me["club"]["id"], club_id)
        p.designs(pm)                      # reading works
        p.PREVIEW_MINUTES = 0
        with self.assertRaises(P.PortalError):
            p.member_from_session(token)


class DesignPageTests(unittest.TestCase):
    founder_club = PortalTests.founder_club

    def test_pages_products_and_work_order(self):
        p, out = make()

        class FakeStudio:
            rows = [{"number": "D2001", "club": "Succession GC", "count": 2, "updated": "2026-12-01T10:00:00Z",
                     "sessionId": "s1", "thumbId": "t1", "proofId": "p1", "orders": {},
                     "pictures": [
                         {"id": "pa1", "batch": "9", "letter": "A", "product": "Fairway", "name": "Camo", "base": False},
                         {"id": "pa0", "batch": "9", "letter": "A", "product": "Driver", "name": "Camo", "base": True},
                         {"id": "pa2", "batch": "9", "letter": "A", "product": "Mallet", "name": "Camo", "base": False},
                         {"id": "pb0", "batch": "9", "letter": "B", "product": "Blade", "name": "Hole 7 art", "base": True},
                     ]}]

            def sessions(self):
                return self.rows

            def download(self, fid):
                return b"\xff\xd8\xff " + fid.encode()

        p.studio = FakeStudio()
        m = self.founder_club(p, out)
        d = p.designs(m)[0]
        self.assertEqual([pg["letter"] for pg in d["pages"]], ["A", "B"])
        # Justin's own order for the pages (Portal Admin)
        p.set_design_order(m["club_id"], "D2001", ["B", "A"])
        self.assertEqual([pg["letter"] for pg in p.designs(m)[0]["pages"]], ["B", "A"])
        self.assertEqual([x["letter"] for x in p.admin_design_pages(m["club_id"], "D2001")["pages"]], ["B", "A"])
        p.set_design_order(m["club_id"], "D2001", ["A", "B"])
        a = d["pages"][0]
        self.assertEqual((a["name"], a["baseProduct"]), ("Camo", "Driver"))
        self.assertEqual([x["product"] for x in a["products"]], ["Driver", "Fairway", "Mallet"])   # sent product first
        club = p.s.get("portal_clubs", id=m["club_id"])
        url = a["products"][1]["url"]
        kind = url.split("/design-file/")[1].split("?")[0].split("/")[2]
        content, mime, _ = p.design_file(club["id"], "D2001", kind, url.split("t=")[1].split("&")[0])
        self.assertEqual((mime, content[-3:]), ("image/jpeg", b"pa1"))
        # each open is logged for Justin; previews aren't
        p.design_opened(m, "D2001"); p.design_opened(m, "D2001")
        p.design_opened({**m, "preview": True}, "D2001")
        p.design_opened({**m, "email": "jrco-test+abcd1234@jrcogolf.com"}, "D2001")   # Test as this customer: not counted
        log = p.admin_club_designs(m["club_id"])["designs"][0]
        self.assertEqual((log["opens"], log["opensThisVersion"]), (2, 2))
        self.assertTrue(log["lastBy"])
        # Justin's list of designs not ordered yet, with prospects that aren't in the portal
        FakeStudio.rows = FakeStudio.rows + [{"number": "D2002", "club": "Brand New Club", "count": 1,
                                              "updated": "2026-12-01T11:00:00Z", "thumbId": "t2", "orders": {}, "pictures": []},
                                             {"number": "D1999", "club": "Succession GC", "count": 1,
                                              "updated": "2026-11-01T11:00:00Z", "orders": {"A": "1700"}, "pictures": []}]
        od = {x["number"]: x for x in p.admin_open_designs()["designs"]}
        self.assertEqual(set(od), {"D2001", "D2002"})
        self.assertEqual(od["D2001"]["opens"], 2)
        self.assertEqual(od["D2001"]["opensSinceSaved"], 2)
        self.assertIsNone(od["D2001"]["remind"])                      # opened today: no nudge yet
        # the two reminder drafts, and sending one (personal greeting, logged so it isn't due again for a week)
        dr = p.reminder_draft(m["club_id"], "D2001", "unopened")
        self.assertIn("{first}", dr["body"]); self.assertTrue(dr["people"])
        self.assertIn("favorites", p.reminder_draft(m["club_id"], "D2001", "quiet")["subject"])
        n0 = len(out.sent)
        r = p.send_reminder(m["club_id"], "D2001", "unopened", [x["id"] for x in dr["people"]], dr["subject"], dr["body"])
        self.assertEqual(len(out.sent) - n0, len(r["sent"]))
        self.assertNotIn("{first}", out.sent[-1]["html"])
        self.assertIn("Book PGA Show Appointment", out.sent[-1]["html"])   # signature links under the sign-off
        self.assertIn("signature", dr)
        self.assertIn("The JR & Co. Team", P.email_signature("info@jrcogolf.com")["text"])
        self.assertIn("Justin Eckard", P.email_signature("justin.eckard@jrcogolf.com")["text"])
        n1 = len(out.sent)
        p._designs_email("someone@club.com", "new", "D2001")              # new-designs email signed the same way
        self.assertIn("Book PGA Show Appointment", out.sent[-1]["html"]); self.assertEqual(len(out.sent), n1 + 1)
        self.assertTrue([a for a in p.s.find("portal_alerts") if a["kind"] == "design_reminder"])
        self.assertEqual(od["D2002"]["club"]["name"], "Brand New Club")   # added on its own
        self.assertIsNone(p.studio_company_sent("Test"))
        t = od["D2002"]["thumbUrl"].split("t=")[1]
        self.assertTrue(p.admin_thumb("t2", t).endswith(b"t2"))
        with self.assertRaises(P.PortalError):
            p.admin_thumb("t1", t)
        FakeStudio.rows = FakeStudio.rows[:1]
        # approving needs a quantity of at least 6 on what they keep
        items = [{"letter": "A", "product": "Driver", "reaction": "love", "qty": 24},
                 {"letter": "A", "product": "Fairway", "reaction": "change", "qty": 4, "note": "Darker green"},
                 {"letter": "B", "product": "Blade", "reaction": "drop"}]
        with self.assertRaises(P.PortalError):
            p.review_design(m, "D2001", "approve", "", items, "2027-03-15", "Member-guest")
        items[1]["qty"] = 12
        ds = p.review_design(m, "D2001", "approve", "Ship to the shop", items, "2027-03-15", "Member-guest")
        self.assertEqual(ds[0]["status"], "approved")
        self.assertEqual(ds[0]["details"]["neededBy"], "2027-03-15")
        mail = [x for x in out.sent if x["to"] == ADMIN and "approved D2001" in x["subject"]][-1]
        self.assertIn("36 pieces", mail["subject"])                       # 24 + 12, the dropped blade not counted
        self.assertIn("/headcover-studio?design=D2001&amp;alert=", mail["html"])
        for bit in ("Darker green", "Not for us", "Hole 7 art", "2027-03-15", "Member-guest"):
            self.assertIn(bit, mail["html"])
        # Start orders: one line per product to order, the rest listed but not ordered
        al = [a for a in p.s.find("portal_alerts") if a["kind"] == "design_approved"][-1]
        kit = p.approval_kit(al["id"])
        self.assertEqual((kit["designNo"], kit["neededBy"], kit["reason"], kit["note"]), ("D2001", "2027-03-15", "Member-guest", "Ship to the shop"))
        self.assertEqual([(x["letter"], x["product"], x["qty"]) for x in kit["lines"]], [("A", "Driver", 24)])
        self.assertEqual([(x["product"], x["note"]) for x in kit["notOrdered"]], [("Fairway", "Darker green")])
        self.assertTrue(kit["company"])
        with self.assertRaises(P.PortalError):   # nothing kept
            p.review_design(m, "D2001", "approve", "", [{"letter": "A", "product": "Driver", "reaction": "drop"}])
        # an order made from design A shows design A's 3D picture
        FakeStudio.rows[0]["orders"] = {"A": "555"}
        p.read_orders = lambda render="UNFORMATTED_VALUE": [
            ["Order #", "Date", "Company Name", "Design", "Product", "Quantity", "Stage", "Image"],
            ["555", "12/1/2026", club["name"], "Camo", "Driver Full", 24, "Embroidery", "https://drive.google.com/file/d/FLATxxxxxxxxxxxxxxxxxxxxxx/view"],
        ]
        p._orders_cache = (0, None)
        o = p.orders(m)["open"][0]
        self.assertIn("pic-pa0", o["imageUrl"])
        self.assertEqual((o["product"], o["status"]), ("Driver", "production"))
        # changes: a note on any product is enough
        ds = p.review_design(m, "D2001", "changes", "", [{"letter": "A", "product": "Mallet", "reaction": "change", "note": "Bigger logo"}])
        self.assertEqual(ds[0]["status"], "changes")


class ProspectTests(unittest.TestCase):
    def test_studio_company_then_account_at_order(self):
        p, out = make()

        class FakeStudio:
            rows = [{"number": "D3001", "club": "Bulle Rock Golf Club", "count": 1, "updated": "2026-12-01T10:00:00Z",
                     "thumbId": "t3", "proofId": "p3", "orders": {},
                     "pictures": [{"id": "x0", "batch": "1", "letter": "A", "product": "Driver", "name": "Rock", "base": True}]}]

            def sessions(self):
                return self.rows

            def download(self, fid):
                return b"\xff\xd8\xff " + fid.encode()

        p.studio = FakeStudio()
        club = p.studio_company_sent("Bulle Rock Golf Club")
        self.assertIsNotNone(club)
        self.assertEqual(p.studio_company_sent("Bulle Rock Golf Club")["id"], club["id"])   # once only
        self.assertTrue(p.needs_account(club))
        p.admin_add_person(club["id"], "Sam", "Rock", "sam@bullerock.com")
        with self.assertRaises(P.PortalError):
            p.admin_add_person(club["id"], "Sam", "Rock", "sam@bullerock.com")
        m, me = signin(p, out, "sam@bullerock.com")
        me = p.save_profile(m, PROFILE)
        m = fresh(p, m["id"])
        self.assertEqual(me["step"], "dashboard")
        self.assertTrue(me["club"]["needsAccount"])
        alerts = lambda: [a for a in p.s.find("portal_alerts") if a["kind"] == "design_approved"]
        p.review_design(m, "D3001", "approve", "", [{"letter": "A", "product": "Driver", "reaction": "love", "qty": 24}])
        self.assertEqual(alerts(), [])   # held until they fill in shipping, billing and tax
        od = {x["number"]: x for x in p.admin_open_designs()["designs"]}
        self.assertEqual(od["D3001"]["status"], "account")
        me = p.order_account(m, ACCOUNT)
        self.assertFalse(me["club"]["needsAccount"])
        self.assertEqual(len(alerts()), 1)
        self.assertTrue(alerts()[0]["payload"]["newAccount"])
        self.assertEqual(p.admin_open_designs()["designs"][0]["status"], "approved")


class MinimumTests(unittest.TestCase):
    def test_standard_and_flexible_minimums(self):
        p, out = make()
        club = p.studio_company_sent("Lakeside Golf Club")
        pages = [{"letter": "A", "name": "Camo", "products": [{"product": "Driver"}, {"product": "Fairway"}]},
                 {"letter": "B", "name": "Bushes", "products": [{"product": "Driver"}]}]
        L = lambda letter, product, q, r="love": {"letter": letter, "product": product, "qty": q, "reaction": r}
        short = lambda lines: p.short_of_minimums(club, pages, lines)
        self.assertIsNone(short([L("A", "Driver", 6), L("A", "Fairway", 6)]))            # 6 + 6 of a design
        self.assertIn("12 in total", short([L("A", "Driver", 6)]))
        self.assertIn("at least 6", short([L("A", "Driver", 4), L("A", "Fairway", 8)]))
        self.assertIsNone(short([L("B", "Driver", 12), L("B", "Valuables Pouch", 12)]))  # custom: 12s, 24 total
        self.assertIn("24 in total", short([L("B", "Driver", 12)]))
        self.assertIn("at least 12", short([L("B", "Driver", 18), L("B", "Fairway", 6)]))
        self.assertIsNone(short([L("A", "Driver", 0, "change")]))                         # changes without a count
        self.assertIsNone(short([L("A", "Driver", 7), L("A", "Fairway", 6)]))              # past the minimum: by 1s
        self.assertIsNone(short([L("B", "Driver", 13), L("B", "Fairway", 12)]))
        self.assertIn("split into 6s across products, like 6 Drivers and 6 Fairways", short([L("A", "Driver", 6)]))
        self.assertIn("split into 12s", short([L("B", "Driver", 12)]))

    def test_custom_shape_is_24_of_one_product(self):
        p, out = make()
        club = p.studio_company_sent("Lakeside Golf Club")
        pages = [{"letter": "A", "name": "Gator", "products": [{"product": "Driver"}], "custom": True, "shape": True}]
        L = lambda product, q: {"letter": "A", "product": product, "qty": q, "reaction": "love"}
        short = lambda lines: p.short_of_minimums(club, pages, lines)
        self.assertIsNone(short([L("Driver", 24)]))
        self.assertIsNone(short([L("Driver", 30)]))
        self.assertIn("can't be split", short([L("Driver", 12), L("Fairway", 12)]))
        self.assertIn("at least 24", short([L("Driver", 12)]))

    def test_owandco_minimums_are_2(self):
        p, out = make()
        club = p.studio_company_sent("Ow&Co. Golf")
        pages = [{"letter": "A", "name": "Camo", "products": [{"product": "Driver"}, {"product": "Fairway"}]},
                 {"letter": "B", "name": "Map", "products": [{"product": "Driver"}]}]
        L = lambda letter, product, q: {"letter": letter, "product": product, "qty": q, "reaction": "love"}
        short = lambda lines: p.short_of_minimums(club, pages, lines)
        self.assertIsNone(short([L("B", "Driver", 2)]))                                    # custom: 2 is enough
        self.assertIsNotNone(short([L("B", "Driver", 1)]))                                 # below 2
        self.assertIsNone(short([L("B", "Driver", 3)]))                                    # then by 1s
        self.assertIsNone(short([L("A", "Driver", 2)]))                                    # stock designs: 2 of each product
        self.assertIsNone(short([L("A", "Driver", 3)]))                                    # then by 1s
        self.assertIsNone(short([L("A", "Driver", 2), L("A", "Fairway", 4)]))
        self.assertEqual(p.rules_for(club)["customDesign"], 2)
        other = p.studio_company_sent("Lakeside Golf Club")
        self.assertEqual(p.rules_for(other)["customDesign"], 24)

    def test_oakmont_is_12_split_by_6s_custom_too(self):
        p, out = make()
        club = p.studio_company_sent("Oakmont Country Club")
        pages = [{"letter": "A", "name": "Camo", "custom": False, "products": [{"product": "Driver"}, {"product": "Fairway"}]},
                 {"letter": "B", "name": "Clubhouse", "custom": True, "products": [{"product": "Driver"}]}]
        L = lambda letter, product, q: {"letter": letter, "product": product, "qty": q, "reaction": "love"}
        short = lambda lines: p.short_of_minimums(club, pages, lines)
        for d in "AB":
            self.assertIsNone(short([L(d, "Driver", 12)]))
            self.assertIsNone(short([L(d, "Driver", 6), L(d, "Fairway", 6)]))
            self.assertIn("at least 12", short([L(d, "Driver", 6)]))
            self.assertIn("at least 6", short([L(d, "Driver", 9), L(d, "Fairway", 3)]))
        self.assertEqual(p.rules_for({"name": "Oakmont CC"})["customDesign"], 12)
        self.assertEqual(p.rules_for({"name": "Oakmont Hills Golf Club"})["customDesign"], 24)


class TestLinkTests(unittest.TestCase):
    def test_test_as_customer_signs_in_for_real(self):
        p, out = make()
        club = p.studio_company_sent("Lakeside Golf Club")
        url = p.test_link(club["id"])
        m = p.member_from_session(url.split("#session=")[1])
        self.assertEqual((m["club_id"], m["status"]), (club["id"], "active"))
        self.assertFalse(m.get("preview"))
        self.assertEqual(p.member_from_session(p.test_link(club["id"]).split("#session=")[1])["id"], m["id"])   # same person


class ChangesReadyTests(unittest.TestCase):
    def test_updated_emails_the_club_but_not_test_logins(self):
        p, out = make()
        club = p.studio_company_sent("Lakeside Golf Club")
        p.admin_add_person(club["id"], "Sam", "Lake", "sam@lakeside.com")
        p.test_link(club["id"])
        a = p.s.insert("portal_alerts", {"kind": "design_changes", "club_id": club["id"], "status": "open",
                                         "payload": {"designNo": "D2001"}})
        self.assertEqual(p.design_saved("D2001"), 1)   # saving clears it from the Inbox...
        self.assertEqual(p.s.get("portal_alerts", id=a["id"])["status"], "done")
        before = len(out.sent)
        p.decide(a["id"], "updated")                     # ...and the email can still go after
        sent = out.sent[before:]
        self.assertEqual([x["to"] for x in sent], ["sam@lakeside.com"])
        self.assertIn("D2001", sent[0]["subject"])


class SecondRoundTests(unittest.TestCase):
    def test_answers_carry_to_the_new_version(self):
        p, out = make()
        club = p.studio_company_sent("Lakeside Golf Club")

        class FakeStudio:
            rows = [{"number": "D4001", "club": "Lakeside Golf Club", "count": 2, "updated": "2026-12-02T10:00:00Z",
                     "orders": {}, "pictures": [
                         {"id": "a", "batch": "1", "letter": "A", "product": "Driver", "name": "Camo", "base": True},
                         {"id": "b", "batch": "1", "letter": "B", "product": "Driver", "name": "Stripe", "base": True}]}]

            def sessions(self):
                return self.rows

            def download(self, fid):
                return b"x"

        p.studio = FakeStudio()
        m = p.member_from_session(p.test_link(club["id"]).split("#session=")[1])
        p.review_design(m, "D4001", "changes", "", [
            {"letter": "A", "product": "Driver", "reaction": "love", "qty": 24},
            {"letter": "B", "product": "Driver", "reaction": "change", "qty": 0, "note": "Darker"}], maybes=[])
        FakeStudio.rows[0]["updated"] = "2026-12-02T12:00:00Z"   # Justin saved the new version
        d = p.designs(m)[0]
        self.assertIsNone(d["details"])
        prev = {x["letter"]: x for x in d["previous"]["items"]}
        self.assertEqual((prev["A"]["reaction"], prev["A"]["qty"], prev["B"]["note"]), ("love", 24, "Darker"))

        with self.assertRaises(P.PortalError) as e:   # a kept design below its total is stopped on a change request too
            p.review_design(m, "D4001", "changes", "", [
                {"letter": "A", "product": "Driver", "reaction": "love", "qty": 6},
                {"letter": "B", "product": "Driver", "reaction": "change", "qty": 0, "note": "Darker"}], maybes=[])
        self.assertIn("at least 12", str(e.exception))


    def test_design_conversation_from_old_requests_and_replies(self):
        p, out = make()
        club = p.studio_company_sent("Lakeside Golf Club")

        class FakeStudio:
            rows = [{"number": "D4002", "club": "Lakeside Golf Club", "count": 1, "updated": "2026-12-02T10:00:00Z",
                     "orders": {}, "pictures": [
                         {"id": "a", "batch": "1", "letter": "A", "product": "Driver", "name": "Sign", "base": True}]}]

            def sessions(self):
                return self.rows

            def download(self, fid):
                return b"x"

        p.studio = FakeStudio()
        m = p.member_from_session(p.test_link(club["id"]).split("#session=")[1])
        p.review_design(m, "D4002", "changes", "Thanks!", [
            {"letter": "A", "product": "Driver", "reaction": "change", "qty": 0, "note": "Make it the sign with a sock"}], maybes=[])
        th = p.designs(m)[0]["threads"]   # an older request shows as the start of the conversation
        self.assertEqual(th["A"][0]["text"], "Make it the sign with a sock")
        self.assertEqual(th[""][0]["text"], "Thanks!")
        p.admin_reply_design(club["id"], "D4002", "A", "We don't make the sock, here's our take")
        p.reply_design(m, "D4002", "A", "Love it")
        th = p.designs(m)[0]["threads"]["A"]
        self.assertEqual([(x["from"], x["text"]) for x in th],
                         [("club", "Make it the sign with a sock"), ("jr", "We don't make the sock, here's our take"), ("club", "Love it")])
        with self.assertRaises(P.PortalError):
            p.reply_design(m, "D4002", "A", "   ")

        class FakeReps:   # the club's sales rep is CC'd on the club's changes and replies
            def club_rep(self, club=None, name=None):
                return {"rep": "Blake"}

            def email_of(self, name):
                return "blake@lybrandgolf.com"

        p.reps = FakeReps()
        p.reply_design(m, "D4002", "A", "One more thing")
        self.assertEqual(out.sent[-1]["cc"], "blake@lybrandgolf.com")
        self.assertIn("replied on D4002", out.sent[-1]["subject"])
        p.review_design(m, "D4002", "changes", "", [
            {"letter": "A", "product": "Driver", "reaction": "change", "qty": 0, "note": "Darker"}], maybes=[])
        self.assertIn("wants changes", out.sent[-1]["subject"])
        self.assertEqual(out.sent[-1]["cc"], "blake@lybrandgolf.com")


class QuestionsInEmailTests(unittest.TestCase):
    def test_studio_replies_ride_along_on_save_and_email(self):
        p, out = make()
        club = p.studio_company_sent("Lakeside Golf Club")

        class FakeStudio:
            rows = [{"number": "D4003", "club": "Lakeside Golf Club", "count": 1, "updated": "2026-12-02T10:00:00Z",
                     "orders": {}, "pictures": [
                         {"id": "a", "batch": "1", "letter": "B", "product": "Driver", "name": "Camo", "base": True}]}]

            def sessions(self):
                return self.rows

            def download(self, fid):
                return b"x"

        p.studio = FakeStudio()
        p.admin_add_person(club["id"], "Sam", "Lake", "sam@lakeside.com")
        p.test_link(club["id"])
        sid = next(x["id"] for x in p.design_recipients("Lakeside Golf Club")["people"] if x["email"] == "sam@lakeside.com")
        # no replies: the email is the usual one
        p.notify_designs(club["id"], "D4003", "changes", [sid])
        self.assertIn("updated designs are ready", out.sent[-1]["subject"])
        self.assertNotIn("question", out.sent[-1]["html"])
        # a reply in the Studio: the next save and email quotes it under the design's name
        p.admin_reply_design(club["id"], "D4003", "B", "Do you mean the logo bigger, or moved up?")
        p.notify_designs(club["id"], "D4003", "changes", [sid])
        m = out.sent[-1]
        self.assertIn("question", m["subject"])
        self.assertIn("Do you mean the logo bigger, or moved up?", m["html"])
        self.assertIn("Design B", m["html"])
        self.assertIn("Answer and see your designs", m["html"])
        # already sent: the one after that doesn't repeat it
        p.notify_designs(club["id"], "D4003", "changes", [sid])
        self.assertNotIn("Do you mean", out.sent[-1]["html"])


class QrCodeTests(unittest.TestCase):
    def _setup(self, updated=None):
        p, out = make()
        club = p.studio_company_sent("Lakeside Golf Club")
        stamp = updated or P.iso()

        class FakeStudio:
            rows = [{"number": "D5001", "club": "Lakeside Golf Club", "count": 1, "updated": stamp, "orders": {},
                     "share": "tok_abcdefgh123", "pictures": [
                         {"id": "a", "batch": "1", "letter": "A", "product": "Driver", "name": "Camo", "base": True},
                         {"id": "b", "batch": "1", "letter": "A", "product": "Fairway", "name": "Camo", "base": False}]}]

            def sessions(self):
                return self.rows

            def download(self, fid):
                return b"x"

        p.studio = FakeStudio()
        return p, out, club

    def test_scan_shows_the_design(self):
        p, out, club = self._setup()
        v = p.qr_view("tok_abcdefgh123")
        self.assertEqual((v["club"], v["number"], len(v["pages"]), v["pages"][0]["product"]), ("Lakeside Golf Club", "D5001", 1, "Driver"))
        self.assertFalse(p.qr_view("tok_notsentyet99")["ready"])

    def _new_person(self, p, out, email):
        p._throttle.clear()
        self.assertEqual(p.qr_start("tok_abcdefgh123", {"email": email}), {"needInfo": True})
        self.assertFalse([x for x in out.sent if x["to"] == email])          # no code until they give their info
        with self.assertRaises(P.PortalError):
            p.qr_start("tok_abcdefgh123", {"email": email, "firstName": "Kim", "lastName": "Ross", "phone": "123"})
        self.assertEqual(p.qr_start("tok_abcdefgh123", {"email": email, "firstName": "Kim", "lastName": "Ross",
                                                        "phone": "(404) 555-0199"}), {"sent": True})
        r = p.verify(email=email, code=out.code_for(email))
        m = p.member_from_session(r["session"])
        return p.qr_join(m, "tok_abcdefgh123"), fresh(p, m["id"])

    def test_known_email_gets_the_code_straight_away(self):
        p, out, club = self._setup()
        p.admin_add_person(club["id"], "Sam", "Lake", "sam@lakeside.com")
        p._throttle.clear()
        self.assertEqual(p.qr_start("tok_abcdefgh123", {"email": "Sam@Lakeside.com"}), {"sent": True})
        self.assertTrue(out.code_for("sam@lakeside.com"))

    def test_new_person_with_the_clubs_email_goes_straight_in(self):
        p, out, club = self._setup()
        sam = p.admin_add_person(club["id"], "Sam", "Lake", "sam@lakeside.com")
        signin(p, out, "sam@lakeside.com")   # Sam signs in, so lakeside.com is the club's address
        j, m = self._new_person(p, out, "kim@lakeside.com")
        self.assertEqual((m["club_id"], m["status"], m["first_name"], m["phone"]), (club["id"], "active", "Kim", "4045550199"))
        self.assertEqual((j["me"]["step"], j["number"]), ("dashboard", "D5001"))

    def test_new_person_with_another_email_waits_for_approval(self):
        p, out, club = self._setup()
        j, m = self._new_person(p, out, "kim.ross@gmail.com")
        self.assertEqual((m["club_id"], m["status"], m["joined_via"]), (club["id"], "pending", "qr"))
        self.assertEqual(j["me"]["step"], "pending")
        alert = [a for a in p.s.find("portal_alerts") if a["kind"] == "join_request"][-1]
        note = out.last_to(ADMIN)
        self.assertIn("kim.ross@gmail.com", note["html"])
        self.assertIn("404.555.0199", note["html"])
        # scanning again doesn't let them in while they wait
        p.qr_join(fresh(p, m["id"]), "tok_abcdefgh123")
        self.assertEqual(fresh(p, m["id"])["status"], "pending")
        p.decide(alert["id"], "approve")
        self.assertEqual(fresh(p, m["id"])["status"], "active")
        self.assertIn("all set", out.last_to("kim.ross@gmail.com")["html"])

    def test_expired_code_shows_only_the_pdf_and_cannot_join(self):
        p, out, club = self._setup(updated="2026-01-01T00:00:00Z")
        self.assertTrue(p.qr_view("tok_abcdefgh123")["pdfOnly"])
        m, _ = signin(p, out, "late@gmail.com")
        with self.assertRaises(P.PortalError):
            p.qr_join(m, "tok_abcdefgh123")


class RecipientTests(unittest.TestCase):
    def test_pick_who_to_email(self):
        p, out = make()
        club = p.studio_company_sent("Lakeside Golf Club")
        p.admin_add_person(club["id"], "Sam", "Lake", "sam@lakeside.com")
        p.admin_add_person(club["id"], "Pat", "Shore", "pat@lakeside.com")
        p.test_link(club["id"])
        r = p.design_recipients("Lakeside Golf Club")
        self.assertEqual(sorted(x["email"] for x in r["people"]), ["pat@lakeside.com", "sam@lakeside.com"])   # no test login
        self.assertEqual(sum(x["checked"] for x in r["people"]), 1)
        pat = next(x for x in r["people"] if x["email"] == "pat@lakeside.com")
        before = len(out.sent)
        p.notify_designs(club["id"], "D5001", "new", [pat["id"]])
        self.assertEqual([x["to"] for x in out.sent[before:]], ["pat@lakeside.com"])
        self.assertIn("new designs", out.sent[-1]["subject"])
        with self.assertRaises(P.PortalError):
            p.notify_designs(club["id"], "D5001", "new", [])


class DayLinkTest(unittest.TestCase):
    def test_day_link_lasts_the_day(self):
        p, out = make()
        r = p.day_link("Pat@SuccessionGolf.com")
        token = r["url"].split("t=")[1]
        self.assertEqual(out.sent, [])   # nothing emailed
        real_now = P.now
        try:
            P.now = lambda: real_now() + dt.timedelta(hours=23)
            self.assertIn("session", p.verify(token=token))
        finally:
            P.now = real_now
        with self.assertRaises(P.PortalError):   # one use
            p.verify(token=token)

    def test_day_link_runs_out(self):
        p, out = make()
        token = p.day_link("pat@successiongolf.com")["url"].split("t=")[1]
        real_now = P.now
        try:
            P.now = lambda: real_now() + dt.timedelta(hours=25)
            with self.assertRaises(P.PortalError):
                p.verify(token=token)
        finally:
            P.now = real_now
