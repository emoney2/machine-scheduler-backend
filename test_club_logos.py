"""Tests for the PGA Show club logo library (no network: a fake session serves pages)."""
import io
import json
import time

from flask import Flask
from PIL import Image

import club_logos as cl


def png(w, h):
    buf = io.BytesIO()
    Image.new("RGBA", (w, h), (10, 40, 90, 255)).save(buf, "PNG")
    return buf.getvalue()


class Resp:
    def __init__(self, body, url, status=200):
        self.content = body if isinstance(body, bytes) else body.encode()
        self.text = body if isinstance(body, str) else ""
        self.url = url
        self.status_code = status


class FakeSession:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def get(self, url, **kw):
        self.calls.append(url)
        if url in self.pages:
            return Resp(self.pages[url], url)
        return Resp("", url, 404)


CLUB_HTML = """<html><head><title>Home | Merion Golf Club</title>
<meta property="og:image" content="/media/clubhouse.jpg">
<link rel="apple-touch-icon" href="/apple.png"></head>
<body><header class="site-header"><a href="/"><img src="/img/merion-logo.png" alt="Merion Golf Club logo"></a>
<a href="https://facebook.com/x"><img src="/img/facebook.png"></a></header>
<section class="hero"><img src="/img/hero-banner.jpg"></section></body></html>"""


def test_find_logo_prefers_header_logo_and_cleans_name():
    s = FakeSession({
        "https://www.meriongolfclub.com/": CLUB_HTML,
        "https://www.meriongolfclub.com/img/merion-logo.png": png(300, 120),
        "https://www.meriongolfclub.com/apple.png": png(180, 180),
    })
    res = cl.find_logo("meriongolfclub.com", s)
    assert res["state"] == "found"
    assert res["confidence"] == "high"
    assert res["name"] == "Merion Golf Club"
    assert res["data"] == png(300, 120)
    assert not any("facebook" in c for c in s.calls)


def test_tiny_favicon_is_low_confidence():
    html = '<html><head><title>Oak Hill</title><link rel="icon" href="/favicon.png"></head><body></body></html>'
    s = FakeSession({"https://www.oakhill.com/": html, "https://www.oakhill.com/favicon.png": png(16, 16)})
    res = cl.find_logo("oakhill.com", s)
    assert res["state"] == "found" and res["confidence"] == "low"


def test_unreachable_site():
    assert cl.find_logo("nowhere.example", FakeSession({}))["state"] == "unreachable"


def test_inline_svg_logo():
    html = ('<html><head><title>Ansley Golf Club</title></head><body><header>'
            '<a href="/"><svg class="logo" viewBox="0 0 10 10"><path d="M0 0h10v10z"/></svg></a></header></body></html>')
    res = cl.find_logo("ansleygc.org", FakeSession({"https://www.ansleygc.org/": html}))
    assert res["state"] == "found" and res["mime"] == "image/svg+xml"


def test_guess_domains_handles_abbreviations():
    assert cl.normalize_club("Denver CC") == "denver country club"
    d = cl.guess_domains("Merion Golf Club")
    assert "meriongolfclub.com" in d[:3]
    assert "denvercc.com" in cl.guess_domains("Denver Country Club")[:4]
    assert "eastlakegolfclub.com" in cl.guess_domains("East Lake GC")


def test_umbrella_domains_are_companies():
    assert cl.umbrella_for("troon.com")["brand"] == "Troon"
    assert cl.umbrella_for("pgatourtpc.com")["brand"] == "TPC"
    assert cl.umbrella_for("fourseasons.com")["brand"] == "Four Seasons"
    assert cl.umbrella_for("discoverylandco.com")["brand"] == "Discovery Land Company"
    assert cl.umbrella_for("meriongolfclub.com") is None


def make_app(monkeypatch, pages):
    fake = FakeSession(pages)
    monkeypatch.setattr(cl, "RESPECT_ROBOTS", False)
    monkeypatch.delenv("BRAVE_SEARCH_API_KEY", raising=False)
    monkeypatch.setattr(cl.requests, "Session", lambda: fake)
    monkeypatch.setattr(cl, "POLITE_DELAY", 0)
    monkeypatch.setattr(cl, "RESPECT_ROBOTS", False)
    app = Flask(__name__)
    cl.register_routes(app, login_required=lambda f: f)
    return app.test_client()


def wait_done(client):
    for _ in range(200):
        st = client.get("/api/club-logos/status").get_json()
        if not st["running"]:
            return st
        time.sleep(0.02)
    raise AssertionError("run did not finish")


def test_run_library_logo_and_umbrella_expansion(monkeypatch):
    invited_list = ('<html><body><a href="/clubs/aspen-glen-club">Aspen Glen Club</a>'
                    '<a href="/clubs/gleneagles-country-club/">Gleneagles Country Club</a>'
                    '<a href="/about">About</a></body></html>')
    aspen = ('<html><head><title>Aspen Glen Club | Invited</title></head><body><header>'
             '<a href="/"><img class="club-logo" src="/aspen-logo.png"></a></header></body></html>')
    pages = {
        "https://www.meriongolfclub.com/": CLUB_HTML,
        "https://www.meriongolfclub.com/img/merion-logo.png": png(300, 120),
        "https://www.invitedclubs.com/clubs": invited_list,
        "https://www.invitedclubs.com/clubs/aspen-glen-club": aspen,
        "https://www.invitedclubs.com/aspen-logo.png": png(240, 160),
    }
    c = make_app(monkeypatch, pages)
    r = c.post("/api/club-logos/run", json={"clubs": [
        {"domain": "meriongolfclub.com", "club": "Merion Gc", "status": "Customer"},
        {"domain": "invitedclubs.com", "club": "Invitedclubs", "status": "Past customer"},
    ]})
    assert r.get_json()["total"] == 2
    st = wait_done(c)
    assert st["library"] == 4  # Merion, Invited itself, and two Invited courses from its club list
    lib = {row["domain"]: row for row in c.get("/api/club-logos/library").get_json()["clubs"]}
    assert lib["meriongolfclub.com"]["name"] == "Merion Golf Club"
    assert lib["invitedclubs.com"]["kind"] == "company"
    aspen_row = lib["invited--aspen-glen-club"]
    assert aspen_row["kind"] == "course" and aspen_row["brand"] == "Invited"
    assert aspen_row["name"] == "Aspen Glen Club"
    img = c.get(aspen_row["logo_url"])
    assert img.status_code == 200 and img.data == png(240, 160)

    # At the show: badge says "Aspen Glen" with an invitedclubs.com email: found in the library.
    hit = c.post("/api/club-logos/lookup", json={"club": "Aspen Glen Club", "email": "dave@invitedclubs.com"}).get_json()
    assert hit["match"] == "library" and hit["club"]["domain"] == "invited--aspen-glen-club"


def test_lookup_tpc_course_from_company_page(monkeypatch):
    tpc = ('<html><head><title>TPC Sawgrass</title></head><body><header><a href="/">'
           '<img src="/sawgrass-logo.png" alt="TPC Sawgrass logo"></a></header></body></html>')
    pages = {"https://www.tpc.com/sawgrass": tpc, "https://www.tpc.com/sawgrass-logo.png": png(200, 200)}
    c = make_app(monkeypatch, pages)
    hit = c.post("/api/club-logos/lookup", json={"club": "TPC Sawgrass", "email": "a@pgatourtpc.com"}).get_json()
    assert hit["match"] == "company page"
    assert hit["club"]["brand"] == "TPC" and hit["club"]["logo_url"]


def test_lookup_guesses_website_for_unknown_club(monkeypatch):
    html = ('<html><head><title>Welcome | Bocaire Country Club</title></head><body><header><a href="/">'
            '<img src="/logo.png" class="logo"></a></header></body></html>')
    pages = {
        "https://bocairecc.com/": html,
        "https://www.bocairecc.com/": html,
        "https://www.bocairecc.com/logo.png": png(220, 220),
    }
    c = make_app(monkeypatch, pages)
    hit = c.post("/api/club-logos/lookup", json={"club": "Bocaire CC", "email": "pro@gmail.com"}).get_json()
    assert hit["match"] == "web" and hit["club"]["domain"] == "bocairecc.com"
    assert hit["club"]["name"] == "Bocaire Country Club"


# ─── Your own logos (Client Portal uploads and Headcover Studio PDFs) ─────────

def studio_pdf(logo_bytes):
    from pypdf import PdfWriter

    w = PdfWriter()
    w.add_blank_page(width=72, height=72)
    w.add_attachment("jrco-studio-logo.png", logo_bytes)
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


class Exec:
    def __init__(self, value):
        self.value = value

    def execute(self):
        return self.value


class FakeDrive:
    def __init__(self, pdfs):
        self.pdfs = pdfs  # {file_id: (name, bytes)}
        self.created = []
        self.updated = []

    def files(self):
        return self

    def list(self, q=None, **kw):
        if "application/pdf" in (q or ""):
            return Exec({"files": [{"id": k, "name": v[0], "size": str(len(v[1]))} for k, v in self.pdfs.items()]})
        return Exec({"files": []})

    def get_media(self, fileId):
        return Exec(self.pdfs[fileId][1])

    def create(self, body=None, media_body=None, fields=None):
        self.created.append(body["name"])
        return Exec({"id": "new"})

    def update(self, fileId=None, media_body=None):
        self.updated.append(fileId)
        return Exec({})


class FakeTable:
    def __init__(self, rows):
        self.rows = rows

    def select(self, *a):
        return self

    def execute(self):
        return type("R", (), {"data": self.rows})()


class FakeBucket:
    def __init__(self, store):
        self.store = store

    def upload(self, path, data, opts):
        self.store[path] = data

    def download(self, path):
        if path not in self.store:
            raise KeyError(path)
        return self.store[path]


class FakeSupabase:
    def __init__(self, clubs, store):
        self.clubs, self.store = clubs, store
        self.storage = self

    def table(self, name):
        return FakeTable(self.clubs)

    def from_(self, bucket):
        return FakeBucket(self.store)


def test_import_own_logos_from_portal_and_studio(monkeypatch):
    monkeypatch.setattr(cl, "POLITE_DELAY", 0)
    monkeypatch.setattr(cl, "RESPECT_ROBOTS", False)
    store = {"club-123/abc.png": png(400, 400)}
    sb = FakeSupabase([{"name": "Ansley Golf Club", "email_domain": "ansleygc.org", "status": "approved",
                        "logos": [{"id": "abc", "path": "club-123/abc.png", "mime": "image/png"}], "primary_logo": "abc"}], store)
    drive = FakeDrive({
        "f1": ("Floridian National Golf Club – Headcover Picks – 2026-11-29.pdf", studio_pdf(png(500, 300))),
        "f2": ("Floridian National Golf Club – JR & Co. Headcover Designs.pdf", studio_pdf(png(10, 10))),
    })
    app = Flask(__name__)
    monkeypatch.setattr(cl.threading, "Thread", lambda **kw: type("T", (), {"start": lambda self: None})())
    cl.register_routes(app, supabase=sb, login_required=lambda f: f, get_drive=lambda: drive)
    c = app.test_client()

    # A website logo already in the library for Ansley gets replaced by the club's own upload.
    store[cl.INDEX_PATH] = json.dumps({"ansleygc.org": {"domain": "ansleygc.org", "name": "Ansley Golf Club",
                                                         "state": "found", "confidence": "low", "logo": "x"}}).encode()
    r = c.post("/api/club-logos/import-own").get_json()
    assert r["imported"] == {"client portal": 1, "headcover studio": 1}
    lib = {row["domain"]: row for row in c.get("/api/club-logos/library").get_json()["clubs"]}
    assert lib["ansleygc.org"]["approved"] and lib["ansleygc.org"]["source"] == "client portal"
    flo = lib["own--floridian-national-golf-club"]
    assert flo["source"] == "headcover studio" and flo["status"] == "Customer"
    # Only the newest presentation per club is used.
    assert c.get(flo["logo_url"]).data == png(500, 300)
    try:
        import googleapiclient  # noqa: F401  (on Render; not always installed locally)
    except ImportError:
        return
    assert drive.created == ["Club Logo Library Report"]


def test_robots_txt_is_respected(monkeypatch):
    monkeypatch.setattr(cl, "_ROBOTS", {})
    s = FakeSession({
        "https://www.private.example/robots.txt": "User-agent: *\nDisallow: /\n",
        "https://www.private.example/": CLUB_HTML,
        "https://www.open.example/robots.txt": "User-agent: *\nDisallow: /members/\n",
        "https://www.open.example/": CLUB_HTML,
    })
    assert cl._fetch(s, "https://www.private.example/") == (None, None)
    html, _ = cl._fetch(s, "https://www.open.example/")
    assert html and "Merion" in html
    assert cl._fetch(s, "https://www.open.example/members/x") == (None, None)


class SearchSession(FakeSession):
    def get(self, url, params=None, headers=None, **kw):
        if "api.search.brave.com" in url:
            return type("R", (), {"status_code": 200, "json": lambda self: {"results": [
                {"title": "Some other club logo", "url": "https://x.example/a", "properties": {"url": "https://img.example/other.png"}},
                {"title": "Seminole Golf Club logo", "url": "https://scorecards.example/seminole",
                 "properties": {"url": "https://img.example/seminole.png"}},
            ]}})()
        return super().get(url, **kw)


def test_logo_search_picks_a_result_naming_the_club(monkeypatch):
    monkeypatch.setattr(cl, "RESPECT_ROBOTS", False)
    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "k")
    s = SearchSession({"https://img.example/other.png": png(300, 300), "https://img.example/seminole.png": png(400, 200)})
    res = cl.search_logo("Seminole Golf Club", s)
    assert res["state"] == "found" and res["confidence"] == "medium"
    assert res["data"] == png(400, 200)
    monkeypatch.delenv("BRAVE_SEARCH_API_KEY")
    assert cl.search_logo("Seminole Golf Club", s)["state"] == "no_logo"


class IconSession:
    def __init__(self, size):
        self.size = size

    def get(self, url, params=None, **kw):
        if self.size is None:
            return Resp("", url, 404)
        return Resp(png(self.size, self.size), url)


def test_site_icon_keeps_big_icons_only():
    res = cl.site_icon("bocairecc.com", IconSession(256))
    assert res["state"] == "found" and res["confidence"] == "low"
    assert cl.site_icon("x.com", IconSession(32))["state"] == "no_logo"
    assert cl.site_icon("x.com", IconSession(None))["state"] == "no_logo"
