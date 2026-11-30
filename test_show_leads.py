"""Tests for the PGA Show badge scanner backend (no network)."""
import io
import json

from flask import Flask

import show_leads as sl

CONTACTS = [
    {"email": "kyle@laderagolfclub.com", "first": "Kyle", "last": "Kumagai", "domain": "laderagolfclub.com", "status": "Prospect"},
    {"email": "mfinger@dupontcc.com", "first": "Matthew", "last": "Finger", "domain": "dupontcc.com", "status": "Customer"},
    {"email": "kyle.smith@gmail.com", "first": "Kyle", "last": "Smith", "domain": "gmail.com", "status": "Prospect"},
    {"email": "jsmith@eastlakegolfclub.com", "first": "Jared", "last": "Smith", "domain": "eastlakegolfclub.com", "status": "Customer"},
]


def test_match_by_first_and_last_name_with_nickname():
    c = sl.match_contact({"first": "Matt", "last": "Finger", "company": "DuPont Country Club"}, CONTACTS)
    assert c["email"] == "mfinger@dupontcc.com"


def test_match_by_last_name_and_club():
    c = sl.match_contact({"first": "J.", "last": "Smith", "company": "East Lake Golf Club"}, CONTACTS)
    assert c["email"] == "jsmith@eastlakegolfclub.com"


def test_last_name_alone_is_not_a_match():
    assert sl.match_contact({"first": "Pete", "last": "Smith", "company": "Pine Valley"}, CONTACTS) is None
    assert sl.match_contact({"first": "Cassy", "last": "Tully", "company": "Cassy Tully - Fine Art"}, CONTACTS) is None


class FakeResp:
    def __init__(self, status, payload):
        self.status_code = status
        self._p = payload
        self.text = json.dumps(payload)

    def json(self):
        return self._p


class FakeAPI:
    def __init__(self, text, status=200):
        self.text, self.status, self.sent = text, status, None

    def post(self, url, headers=None, json=None, timeout=None):
        self.sent = json
        return FakeResp(self.status, {"content": [{"type": "text", "text": self.text}]})


def test_read_badge_parses_claude_reply():
    api = FakeAPI('Here you go: {"first":"Cassy","last":"Tully","title":"Owner / Artist","company":"Cassy Tully - Fine Art",'
                  '"city":"Aberdeen","state":"nc","badge_id":"1505803526202707-SZL-02","badge_type":"ATTENDEE","confidence":"high"}')
    out = sl.read_badge_image(b"jpegbytes", api_key="k", session=api)
    assert out["first"] == "Cassy" and out["state"] == "NC"
    assert out["badge_id"] == "1505803526202707-SZL-02"
    assert api.sent["messages"][0]["content"][0]["type"] == "image"


def test_read_badge_without_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert sl.read_badge_image(b"x")["error"] == "no_api_key"


def make_client(monkeypatch, reply=None):
    app = Flask(__name__)
    sl.register_routes(app, login_required=lambda f: f)
    if reply is not None:
        monkeypatch.setattr(sl, "read_badge_image", lambda data, mime="image/jpeg": reply)
    return app.test_client()


def test_scan_save_list_export(monkeypatch):
    c = make_client(monkeypatch, reply={"first": "Kyle", "last": "Kumagai", "company": "Ladera Golf Club",
                                        "title": "Head Golf Professional", "city": "", "state": "",
                                        "badge_id": "123-ABC", "badge_type": "ATTENDEE", "confidence": "high"})
    r = c.post("/api/show-leads/read-badge", data={"photo": (io.BytesIO(b"img"), "badge.jpg")},
               content_type="multipart/form-data").get_json()
    assert r["badge"]["last"] == "Kumagai"
    lead_id = r["lead_id"]

    saved = c.post("/api/show-leads/save", json={"lead_id": lead_id, **r["badge"], "email": "kyle@laderagolfclub.com",
                                                 "interest": "Hot", "interested_in": ["Headcovers", "Towels"],
                                                 "notes": "Wants camo mallet"}).get_json()
    assert saved["ok"]
    # Editing the same lead updates it rather than adding a second row.
    c.post("/api/show-leads/save", json={"lead_id": lead_id, "first": "Kyle", "last": "Kumagai", "interest": "Warm"})
    leads = c.get("/api/show-leads/list").get_json()["leads"]
    assert len(leads) == 1 and leads[0]["Interest"] == "Warm"

    csv_text = c.get("/api/show-leads/export.csv").data.decode()
    assert csv_text.splitlines()[0].startswith("Lead ID,Scanned,First,Last")
    assert "Kumagai" in csv_text


def test_scan_without_key_still_returns_a_lead(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    c = make_client(monkeypatch)
    r = c.post("/api/show-leads/read-badge", data={"photo": (io.BytesIO(b"img"), "badge.jpg")},
               content_type="multipart/form-data").get_json()
    assert r["read_error"] == "no_api_key" and r["lead_id"]
