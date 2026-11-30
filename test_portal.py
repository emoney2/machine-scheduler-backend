import datetime as dt
import re
import unittest

import portal as P


class Outbox:
    def __init__(self):
        self.sent = []

    def __call__(self, to, subject, html_body, text):
        self.sent.append({"to": to, "subject": subject, "html": html_body, "text": text})
        return True

    def last_to(self, to):
        return [m for m in self.sent if m["to"] == to.strip().lower()][-1]

    def code_for(self, to):
        return re.search(r"code (\d{6})", self.last_to(to)["text"]).group(1)

    def token_for(self, to):
        return re.search(r"verify\?t=([\w-]+)", self.last_to(to)["text"]).group(1)


ADMIN = "owner@example.test"


def make():
    out = Outbox()
    p = P.Portal(P.MemoryStore(), "test-secret", "https://app.test/portal", "https://app.test/portal-admin",
                 "https://api.test", ADMIN, send=out)
    return p, out


PROFILE = {"firstName": "Pat", "lastName": "Lee", "role": "Director of Golf", "phone": "(404) 555-0101",
           "notify": "Both", "acceptTerms": True}
CLUB = {"name": "Succession Golf Club", "clubType": "Private", "holes": "18",
        "shipTo": {"line1": "1 Fairway Dr", "city": "Suwanee", "state": "GA", "zip": "30024"},
        "interests": ["Driver", "Blade", "Nope"], "colors": ["#123456", "bad"]}


def signin(p, out, email, by_code=False):
    p._throttle.clear()
    p.start_signin(email)
    if by_code:
        r = p.verify(email=email, code=out.code_for(email))
    else:
        r = p.verify(token=out.token_for(email))
    return p.member_from_session(r["session"]), r["me"]


def approve_open(p, kind):
    a = next(a for a in p.inbox() if a["kind"] == kind)
    return p.decide(a["id"], "approve")


class PortalTests(unittest.TestCase):
    def founder_club(self, p, out, email="pat@successiongolf.com"):
        m, me = signin(p, out, email)
        self.assertEqual(me["step"], "profile")
        me = p.save_profile(m, PROFILE)
        self.assertEqual(me["step"], "club")
        me = p.create_club(m, CLUB)
        self.assertEqual(me["step"], "pending")
        approve_open(p, "new_club")
        m = p.s.get("portal_members", id=m["id"])
        self.assertEqual(p.me(m)["step"], "dashboard")
        return m

    def test_signin_link_and_code(self):
        p, out = make()
        m, me = signin(p, out, "Pat@SuccessionGolf.com ")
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
        for _ in range(5):
            with self.assertRaises(P.PortalError):
                p.verify(email="a@b.com", code="000000" if out.code_for("a@b.com") != "000000" else "111111")
        with self.assertRaises(P.PortalError) as e:
            p.verify(email="a@b.com", code=out.code_for("a@b.com"))
        self.assertEqual(e.exception.status, 429)

    def test_throttle(self):
        p, out = make()
        p.start_signin("a@b.com")
        with self.assertRaises(P.PortalError):
            p.start_signin("a@b.com")

    def test_profile_requires_terms_and_phone(self):
        p, out = make()
        m, _ = signin(p, out, "a@b.com")
        with self.assertRaises(P.PortalError):
            p.save_profile(m, {**PROFILE, "acceptTerms": False})
        with self.assertRaises(P.PortalError):
            p.save_profile(m, {**PROFILE, "phone": "123"})

    def test_new_club_approval_flow_and_emails(self):
        p, out = make()
        m = self.founder_club(p, out)
        club = p.s.get("portal_clubs", id=m["club_id"])
        self.assertEqual(club["email_domain"], "successiongolf.com")
        self.assertEqual(club["interests"], ["Driver", "Blade"])
        self.assertEqual(club["colors"], ["#123456"])
        self.assertTrue(any("New club wants in" in s["subject"] for s in out.sent if s["to"] == ADMIN))
        self.assertTrue(any("is ready" in s["subject"] for s in out.sent if s["to"] == m["email"]))

    def test_staff_with_club_email_join_automatically(self):
        p, out = make()
        self.founder_club(p, out)
        m, me = signin(p, out, "asst@successiongolf.com")
        self.assertEqual(m["status"], "active")
        me = p.save_profile(m, {**PROFILE, "firstName": "Sam", "role": "Assistant Pro"})
        self.assertEqual(me["step"], "dashboard")
        self.assertEqual(me["club"]["name"], "Succession Golf Club")
        self.assertIn("new_member", [a["kind"] for a in p.inbox()])

    def test_gmail_invite_needs_justin(self):
        p, out = make()
        director = self.founder_club(p, out)
        r = p.invite(director, "buddy@gmail.com")
        self.assertTrue(r["needsApproval"])
        self.assertTrue(any(s["subject"].startswith("Approve buddy@gmail.com") for s in out.sent))
        # Before approval they can't get in.
        m, me = signin(p, out, "buddy@gmail.com")
        self.assertEqual(me["step"], "profile")
        m = p.s.get("portal_members", id=m["id"])
        me = p.save_profile(m, {**PROFILE, "role": "Assistant Pro"})
        self.assertEqual(me["step"], "pending")
        approve_open(p, "outside_invite")
        m = p.s.get("portal_members", id=m["id"])
        self.assertEqual(p.me(m)["step"], "dashboard")

    def test_competitor_invite_declined(self):
        p, out = make()
        director = self.founder_club(p, out)
        p.invite(director, "mike@competitor.com")
        a = next(a for a in p.inbox() if a["kind"] == "outside_invite")
        p.decide(a["id"], "decline")
        m, me = signin(p, out, "mike@competitor.com")
        self.assertIn(me["step"], ("profile", "club"))
        self.assertIsNone(m.get("club_id"))

    def test_same_domain_invite_sends_email(self):
        p, out = make()
        director = self.founder_club(p, out)
        r = p.invite(director, "headpro@successiongolf.com")
        self.assertFalse(r["needsApproval"])
        self.assertIn("added you", out.last_to("headpro@successiongolf.com")["html"])
        m, _ = signin(p, out, "headpro@successiongolf.com")
        self.assertEqual(m["status"], "active")

    def test_join_existing_club_by_search(self):
        p, out = make()
        self.founder_club(p, out)
        m, _ = signin(p, out, "pro@gmail.com")
        p.save_profile(m, PROFILE)
        found = p.find_clubs("success")
        self.assertEqual(found[0]["name"], "Succession Golf Club")
        me = p.join_club(m, found[0]["id"])
        self.assertEqual(me["step"], "pending")
        approve_open(p, "join_request")
        self.assertEqual(p.me(p.s.get("portal_members", id=m["id"]))["step"], "dashboard")

    def test_creating_duplicate_club_joins_instead(self):
        p, out = make()
        self.founder_club(p, out)
        m, _ = signin(p, out, "other@gmail.com")
        p.save_profile(m, PROFILE)
        me = p.create_club(m, {**CLUB, "name": "succession G.C."})
        self.assertEqual(me["step"], "pending")
        self.assertEqual(me["club"]["name"], "Succession Golf Club")

    def test_removed_member_loses_access_club_keeps_history(self):
        p, out = make()
        director = self.founder_club(p, out)
        asst, _ = signin(p, out, "asst@successiongolf.com")
        p.save_profile(asst, {**PROFILE, "role": "Assistant Pro"})
        sess = p.session_for(p.s.get("portal_members", id=asst["id"]))
        p.remove(director, asst["id"])
        with self.assertRaises(P.PortalError) as e:
            p.member_from_session(sess)
        self.assertEqual(e.exception.status, 401)
        club = p.s.get("portal_clubs", id=director["club_id"])
        self.assertEqual(club["status"], "approved")

    def test_assistant_cannot_remove_others(self):
        p, out = make()
        director = self.founder_club(p, out)
        asst, _ = signin(p, out, "asst@successiongolf.com")
        asst = p.s.get("portal_members", id=asst["id"])
        p.save_profile(asst, {**PROFILE, "role": "Assistant Pro"})
        asst = p.s.get("portal_members", id=asst["id"])
        with self.assertRaises(P.PortalError):
            p.remove(asst, director["id"])

    def test_joe_schmo_moves_clubs(self):
        p, out = make()
        # Joe at Peachtree on a Gmail
        joe, _ = signin(p, out, "joe@gmail.com")
        p.save_profile(joe, {**PROFILE, "firstName": "Joe", "lastName": "Schmo", "phone": "4045550199"})
        p.create_club(p.s.get("portal_members", id=joe["id"]), {**CLUB, "name": "Peachtree Golf Club"})
        approve_open(p, "new_club")
        peachtree_id = p.s.get("portal_members", id=joe["id"])["club_id"]
        # Joe leaves; Peachtree's director removes him.
        p._remove_member(p.s.get("portal_members", id=joe["id"]))
        # Joe signs in again with the same email and starts a new club
        joe2, me = signin(p, out, "joe@gmail.com")
        self.assertNotEqual(joe2["id"], joe["id"])
        self.assertEqual(me["step"], "profile")
        p.save_profile(joe2, {**PROFILE, "firstName": "Joe", "lastName": "Schmo", "phone": "4045550199"})
        p.create_club(p.s.get("portal_members", id=joe2["id"]), {**CLUB, "name": "Joe Schmo Golf Club"})
        moves = [a for a in p.inbox() if a["kind"] == "moved"]
        self.assertEqual(len(moves), 1)
        self.assertEqual(moves[0]["payload"]["fromClub"], "Peachtree Golf Club")
        self.assertTrue(any("moved to Joe Schmo Golf Club" in s["subject"] for s in out.sent))
        # Peachtree still exists and still owns its history
        self.assertEqual(p.s.get("portal_clubs", id=peachtree_id)["status"], "approved")

    def test_prev_club_answer_flags_move(self):
        p, out = make()
        self.founder_club(p, out)
        m, _ = signin(p, out, "newpro@riverclub.com")
        p.save_profile(m, {**PROFILE, "prevClub": "Succession GC"})
        p.create_club(p.s.get("portal_members", id=m["id"]), {**CLUB, "name": "River Club"})
        moves = [a for a in p.inbox() if a["kind"] == "moved"]
        self.assertEqual(moves[0]["payload"]["fromClub"], "Succession Golf Club")

    def test_inactive_sweep(self):
        p, out = make()
        director = self.founder_club(p, out)
        old = P.iso(P.now() - dt.timedelta(days=200))
        p.s.update("portal_members", director["id"], {"last_seen_at": old, "last_login_at": old})
        self.assertEqual(p.sweep_inactive(), 1)
        self.assertEqual(p.sweep_inactive(), 0)
        a = next(a for a in p.inbox() if a["kind"] == "inactive")
        p.decide(a["id"], "remove")
        self.assertEqual(p.s.get("portal_members", id=director["id"])["status"], "removed")

    def test_email_decision_link(self):
        p, out = make()
        m, _ = signin(p, out, "pat@successiongolf.com")
        p.save_profile(m, PROFILE)
        p.create_club(m, CLUB)
        html_body = [s for s in out.sent if s["to"] == ADMIN and "New club" in s["subject"]][-1]["html"]
        token = re.search(r"/portal-decide/([^\"]+)\" [^>]*>Approve club", html_body).group(1)
        r = p.decide_from_link(token)
        self.assertEqual(r["action"], "approve")
        self.assertTrue(p.decide_from_link(token)["already"])
        with self.assertRaises(P.PortalError):
            p.decide_from_link(token + "x")


class FlaskRoutesTest(unittest.TestCase):
    def test_routes(self):
        from flask import Flask
        app = Flask(__name__)
        app.secret_key = "k"

        def login_required(f):
            return f

        import os
        os.environ["PORTAL_SWEEP"] = "0"
        portal = P.register_routes(app, supabase=None, login_required=login_required)
        out = Outbox()
        portal.send = out
        c = app.test_client()
        self.assertEqual(c.post("/api/portal/auth/start", json={"email": "nope"}).status_code, 400)
        self.assertEqual(c.post("/api/portal/auth/start", json={"email": "pat@successiongolf.com"}).status_code, 200)
        r = c.post("/api/portal/auth/verify", json={"token": out.token_for("pat@successiongolf.com")}).get_json()
        h = {"Authorization": "Portal " + r["session"]}
        self.assertEqual(c.get("/api/portal/me").status_code, 401)
        self.assertEqual(c.get("/api/portal/me", headers={"Authorization": "Bearer x"}).status_code, 401)
        self.assertEqual(c.post("/api/portal/profile", json=PROFILE, headers=h).get_json()["me"]["step"], "club")
        self.assertEqual(c.post("/api/portal/club/create", json=CLUB, headers=h).get_json()["me"]["step"], "pending")
        inbox = c.get("/api/portal/admin/inbox").get_json()["alerts"]
        c.post("/api/portal/admin/decide", json={"alertId": inbox[0]["id"], "action": "approve"})
        self.assertEqual(c.get("/api/portal/me", headers=h).get_json()["me"]["step"], "dashboard")
        self.assertEqual(len(c.get("/api/portal/club/members", headers=h).get_json()["members"]), 1)
        self.assertEqual(c.get("/portal-decide/garbage").status_code, 400)


if __name__ == "__main__":
    unittest.main()
