"""Club logo library for the PGA Show badge scanner.

Finds each club's logo and proper name from its website, keeps the results in the
Supabase "portal-logos" bucket under club-library/, and serves them to the scanner.

Routes (all behind the normal app login):
  POST /api/club-logos/run            start (or resume) finding logos for the club list
  GET  /api/club-logos/status         progress of the current run
  GET  /api/club-logos/library        every club: name, domain, status, logo, confidence
  GET  /api/club-logos/logo/<domain>  the saved logo image
  POST /api/club-logos/lookup         live lookup for a club that isn't in the library
  POST /api/club-logos/review         approve a logo, pick another candidate, or upload one

The club list comes from the request body ({"clubs": [...]}) or, when the body has none,
from a private Google Drive file named "PGA Show Club List" (CSV with domain, club, status).
Nothing about the client list is stored in this repository.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import threading
import time
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from flask import Blueprint, Response, jsonify, request

log = logging.getLogger(__name__)

BUCKET = "portal-logos"
PREFIX = "club-library/"
INDEX_PATH = PREFIX + "index.json"
SEED_FILE_NAME = "PGA Show Club List"
REPORT_NAME = "Club Logo Library Report"
OWN_MARK = PREFIX + "own-imported.json"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
ROBOTS_NAME = "*"  # follow the rules a site sets for all bots
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
TIMEOUT = 12
SECOND_MARK = PREFIX + "second-try-v2.json"
POLITE_DELAY = 0.5
WORKERS = 4
RESPECT_ROBOTS = True  # tests switch this off
MIN_SIDE = 48  # logos smaller than this (favicons) only count as a last resort

# Words that name the kind of club rather than the club itself; used to clean titles.
TITLE_NOISE = re.compile(
    r"\b(home|welcome( to)?|official (site|website)|homepage|private (club|golf club)|members? only)\b",
    re.I,
)


# ─── Storage ──────────────────────────────────────────────────────────────────

class SupabaseFiles:
    def __init__(self, client):
        self.c = client

    def put(self, path, data, mime):
        self.c.storage.from_(BUCKET).upload(path, data, {"content-type": mime, "upsert": "true"})

    def get(self, path):
        try:
            return self.c.storage.from_(BUCKET).download(path)
        except Exception:
            return None


class MemoryFiles:
    """Used when Supabase isn't configured (local runs and tests)."""

    def __init__(self):
        self.files = {}

    def put(self, path, data, mime):
        self.files[path] = (data, mime)

    def get(self, path):
        hit = self.files.get(path)
        return hit[0] if hit else None


# ─── Finding a logo on a club website ─────────────────────────────────────────

_ROBOTS = {}
_ROBOTS_LOCK = threading.Lock()


def allowed_by_robots(url, session=None):
    """Respect each site's robots.txt: if it asks bots to stay away from a page, we do."""
    from urllib.robotparser import RobotFileParser

    p = urlparse(url)
    if not p.scheme.startswith("http"):
        return True
    host = f"{p.scheme}://{p.netloc}"
    with _ROBOTS_LOCK:
        rp = _ROBOTS.get(host)
    if rp is None:
        rp = RobotFileParser()
        try:
            r = (session or requests).get(host + "/robots.txt", timeout=6, headers=HEADERS)
            if r.status_code in (401, 403):
                rp.disallow_all = True
            elif r.status_code >= 400:
                rp.allow_all = True
            else:
                rp.parse(r.text.splitlines())
        except Exception:
            rp.allow_all = True
        with _ROBOTS_LOCK:
            _ROBOTS[host] = rp
    try:
        return rp.can_fetch(ROBOTS_NAME, url)
    except Exception:
        return True


def _fetch(session, url, *, binary=False, timeout=TIMEOUT):
    if RESPECT_ROBOTS and not allowed_by_robots(url, session):
        return None, None
    try:
        r = session.get(url, timeout=timeout, allow_redirects=True, headers=HEADERS)
    except Exception:
        return None, None
    if r.status_code >= 400:
        return None, None
    return (r.content if binary else r.text), r.url


def _clean_title(text, domain):
    if not text:
        return ""
    parts = re.split(r"\s+[|\-–—:•]\s+", text.strip())
    # Prefer the part that looks like a club name.
    def score(p):
        s = 0
        if re.search(r"\b(club|country|golf|links|national|cc|gc|yacht|hunt|field)\b", p, re.I):
            s += 3
        if TITLE_NOISE.fullmatch(p.strip()):
            s -= 5
        return s - len(p) / 100
    best = max(parts, key=score)
    best = TITLE_NOISE.sub("", best).strip(" -|,")
    return re.sub(r"\s{2,}", " ", best)[:80]


def _candidates(html, base_url):
    """Possible logos on a page, best first, as dicts {url, why, score}."""
    soup = BeautifulSoup(html, "lxml")
    found = []

    def add(src, why, score):
        if not src or (src.startswith("data:") and not src.startswith("data:image/svg") and len(src) < 200):
            return  # empty or a lazy-load placeholder
        url = src if src.startswith("data:") else urljoin(base_url, src.strip())
        if any(c["url"] == url for c in found):
            return
        found.append({"url": url, "why": why, "score": score})

    header = soup.find(["header"]) or soup.find(attrs={"class": re.compile(r"header|masthead|navbar", re.I)})
    for img in soup.find_all("img"):
        attrs = " ".join(
            str(img.get(k) or "") for k in ("src", "alt", "class", "id", "data-src", "title")
        ).lower()
        parent_attrs = " ".join(
            " ".join(p.get("class") or []) + " " + str(p.get("id") or "") for p in img.parents if p.name in ("a", "div", "span", "figure")
        ).lower()[:400]
        src = img.get("src") or img.get("data-src") or img.get("data-lazy-src")
        if not src:
            srcset = img.get("srcset") or ""
            src = srcset.split(",")[-1].strip().split(" ")[0] if srcset else None
        score = 0
        if "logo" in attrs:
            score += 6
        if "logo" in parent_attrs or "brand" in parent_attrs:
            score += 4
        if header and header in img.parents:
            score += 3
        link = img.find_parent("a")
        if link and urlparse(urljoin(base_url, link.get("href") or "")).path in ("", "/"):
            score += 3  # the image that links home is almost always the logo
        if re.search(r"sprite|icon-|social|facebook|instagram|twitter|youtube|banner|hero|slide", attrs):
            score -= 5
        if score > 0:
            add(src, "page image", score)

    for svg in (header.find_all("svg") if header else []):
        attrs = " ".join(str(svg.get(k) or "") for k in ("class", "id", "aria-label")).lower()
        if "logo" in attrs or (svg.find_parent("a") and len(str(svg)) > 600):
            add("data:image/svg+xml;utf8," + str(svg), "inline svg", 5)

    for sel, why, score in (
        ({"property": "og:image"}, "og:image", 1),
        ({"name": "twitter:image"}, "twitter:image", 1),
    ):
        tag = soup.find("meta", attrs=sel)
        if tag and tag.get("content"):
            add(tag["content"], why, score)

    icons = []
    for link in soup.find_all("link", rel=True):
        rel = " ".join(link.get("rel")).lower()
        if "icon" in rel and link.get("href"):
            size = 0
            m = re.search(r"(\d+)x\d+", link.get("sizes") or "")
            if m:
                size = int(m.group(1))
            if "apple-touch" in rel:
                size = max(size, 180)
            icons.append((size, link["href"]))
    for size, href in sorted(icons, reverse=True)[:2]:
        add(href, f"site icon {size or ''}".strip(), 0)

    found.sort(key=lambda c: -c["score"])
    return found, soup


def _image_info(data):
    """(width, height, mime) for raster images, or (0, 0, 'image/svg+xml')."""
    head = data[:400].lstrip().lower()
    if head.startswith(b"<svg") or head.startswith(b"<?xml") and b"<svg" in data[:2000].lower():
        return 0, 0, "image/svg+xml"
    try:
        from PIL import Image

        im = Image.open(io.BytesIO(data))
        fmt = (im.format or "png").lower()
        return im.width, im.height, {"jpeg": "image/jpeg", "ico": "image/x-icon"}.get(fmt, f"image/{fmt}")
    except Exception:
        return None


def _as_png(data, mime):
    """Icons and odd formats become PNG so every browser shows them."""
    if mime in ("image/png", "image/jpeg", "image/svg+xml", "image/webp"):
        return data, mime
    try:
        from PIL import Image

        im = Image.open(io.BytesIO(data))
        if getattr(im, "n_frames", 1) > 1:
            im.seek(im.n_frames - 1)  # ICO files list sizes; the last is usually largest
        out = io.BytesIO()
        im.convert("RGBA").save(out, "PNG")
        return out.getvalue(), "image/png"
    except Exception:
        return data, mime


def find_logo(domain, session=None, url=None):
    """Visit a club's site (or one page of it); return {name, site, logo bytes, mime, confidence, candidates}."""
    session = session or requests.Session()
    domain = domain.strip().lower().removeprefix("www.")
    html, final = None, None
    tries = [url] if url else [f"https://www.{domain}/", f"https://{domain}/", f"http://www.{domain}/"]
    for u in tries:
        html, final = _fetch(session, u)
        if html:
            break
    if not html:
        return {"domain": domain, "state": "unreachable"}

    cands, soup = _candidates(html, final)
    site_name = soup.find("meta", attrs={"property": "og:site_name"})
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    name = _clean_title((site_name.get("content") if site_name else "") or title, domain)

    best = None
    tried = []
    for cand in cands[:6]:
        if cand["url"].startswith("data:image/svg+xml;utf8,"):
            data = cand["url"].split(",", 1)[1].encode()
        else:
            data, _ = _fetch(session, cand["url"], binary=True)
        if not data:
            continue
        info = _image_info(data)
        if not info:
            continue
        w, h, mime = info
        small = mime != "image/svg+xml" and max(w, h) < MIN_SIDE
        conf = "high" if cand["score"] >= 6 and not small else ("medium" if cand["score"] >= 3 and not small else "low")
        tried.append({"url": cand["url"][:300], "why": cand["why"], "width": w, "height": h, "confidence": conf})
        if best is None or (best["confidence"] == "low" and conf != "low"):
            data, mime = _as_png(data, mime)
            best = {"data": data, "mime": mime, "confidence": conf, "why": cand["why"]}
        if best and best["confidence"] == "high":
            break

    result = {"domain": domain, "site": final, "name": name, "candidates": tried}
    if not best:
        result["state"] = "no_logo"
        return result
    result.update(state="found", confidence=best["confidence"], why=best["why"], data=best["data"], mime=best["mime"])
    return result


# ─── Logo search (Brave Search API) ───────────────────────────────────────────

ICON_SERVICE = "https://t1.gstatic.com/faviconV2"
ICON_MIN = 96  # smaller than this is a tiny favicon, not usable as a logo


def site_icon(domain, session=None):
    """The site's own icon at large size, from Google's public favicon service (the one browsers
    use for tabs and bookmarks). Most clubs use their crest. Doesn't touch the club's site."""
    session = session or requests.Session()
    try:
        r = session.get(ICON_SERVICE, params={"client": "SOCIAL", "type": "FAVICON", "fallback_opts": "TYPE,SIZE,URL",
                                              "url": f"https://{domain}", "size": "256"},
                        headers=HEADERS, timeout=12)
    except Exception:
        return {"state": "no_logo"}
    if r.status_code != 200:  # 404 = the site has no icon of its own
        return {"state": "no_logo"}
    info = _image_info(r.content or b"")
    if not info:
        return {"state": "no_logo"}
    w, h, mime = info
    if mime != "image/svg+xml" and max(w, h) < ICON_MIN:
        return {"state": "no_logo"}
    data, mime = _as_png(r.content, mime)
    return {"state": "found", "confidence": "low", "why": "site icon", "data": data, "mime": mime,
            "candidates": [{"url": f"site icon for {domain}", "why": "site icon", "width": w, "height": h,
                            "confidence": "low"}]}


def search_key():
    return os.environ.get("BRAVE_SEARCH_API_KEY", "").strip()


def search_logo(club, session=None):
    """Image search for the club's logo. Takes the first result whose title or address names the club,
    that is a real image of decent size, from a host whose robots.txt allows it. Marked 'medium'
    so it gets a quick look on the review page."""
    key = search_key()
    if not key or not club:
        return {"state": "no_logo"}
    session = session or requests.Session()
    try:
        r = session.get("https://api.search.brave.com/res/v1/images/search",
                        params={"q": f"{club} golf logo", "count": 10, "safesearch": "strict"},
                        headers={"X-Subscription-Token": key, "Accept": "application/json"}, timeout=15)
        results = r.json().get("results", []) if r.status_code == 200 else []
    except Exception:
        log.exception("[club-logos] logo search failed for %s", club)
        return {"state": "error"}
    want = [w for w in normalize_club(club).split() if w not in STOP and w not in ("club", "country", "golf")]
    tried = []
    for item in results:
        url = (item.get("properties") or {}).get("url") or (item.get("thumbnail") or {}).get("src") or ""
        about = normalize_club(f"{item.get('title', '')} {item.get('url', '')} {url}")
        if not url or (want and not any(w in about for w in want)):
            continue
        data, _ = _fetch(session, url, binary=True)
        info = _image_info(data or b"")
        if not info:
            continue
        w, h, mime = info
        if mime != "image/svg+xml" and max(w, h) < 120:
            continue
        tried.append({"url": url[:300], "why": "logo search", "width": w, "height": h, "confidence": "medium"})
        data, mime = _as_png(data, mime)
        return {"state": "found", "confidence": "medium", "why": "logo search", "data": data, "mime": mime,
                "site": item.get("url"), "candidates": tried}
    return {"state": "no_logo", "candidates": tried}


# ─── Management companies ─────────────────────────────────────────────────────
# Their email domain names the company, not the course. The badge names the course, so
# for these the scanner always looks up the badge text, and the company logo is only
# a fallback. "clubs" is a page listing their courses and "link" picks course links on it;
# "page" builds the likely page for one course from its name.
UMBRELLAS = {
    "troon.com": {"brand": "Troon"},
    "troongolf.com": {"brand": "Troon"},
    "invitedclubs.com": {
        "brand": "Invited",
        "clubs": "https://www.invitedclubs.com/clubs",
        "link": r"/clubs/[a-z0-9-]+/?$",
        "page": "https://www.invitedclubs.com/clubs/{slug}",
    },
    "clubcorp.com": {"brand": "Invited (ClubCorp)"},
    "pgatourtpc.com": {"brand": "TPC", "page": "https://www.tpc.com/{slug}"},
    "tpc.com": {"brand": "TPC", "page": "https://www.tpc.com/{slug}"},
    "fourseasons.com": {"brand": "Four Seasons"},
    "discoverylandco.com": {"brand": "Discovery Land Company"},
    "discoveryland.com": {"brand": "Discovery Land Company"},
    "kempersports.com": {"brand": "KemperSports"},
    "arcisgolf.com": {"brand": "Arcis Golf"},
    "rtjgolf.com": {"brand": "Robert Trent Jones Golf Trail"},
    "trumpgolf.com": {"brand": "Trump Golf"},
    "trumphotels.com": {"brand": "Trump Hotels"},
    "vailresorts.com": {"brand": "Vail Resorts"},
    "omnihotels.com": {"brand": "Omni"},
    "auberge.com": {"brand": "Auberge"},
    "aubergeresorts.com": {"brand": "Auberge"},
    "hilton.com": {"brand": "Hilton"},
    "marriott.com": {"brand": "Marriott"},
    "hyatt.com": {"brand": "Hyatt"},
    "ritzcarlton.com": {"brand": "Ritz-Carlton"},
    "billycasper.com": {"brand": "Billy Casper Golf"},
    "indigogolf.com": {"brand": "Indigo Golf Partners"},
    "landmarkgolf.com": {"brand": "Landmark Golf"},
    "concertgolfpartners.com": {"brand": "Concert Golf Partners"},
    "escalantegolf.com": {"brand": "Escalante Golf"},
    "honoursgolf.com": {"brand": "Honours Golf"},
}


def umbrella_for(domain):
    return UMBRELLAS.get((domain or "").lower().removeprefix("www."))


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


# ─── Guessing a website for a club that isn't in the library ──────────────────

STOP = {"the", "of", "at", "and", "&"}
KIND = [
    ("country club", ["countryclub", "cc"]),
    ("golf and country club", ["gcc", "golfandcountryclub", "golfcc"]),
    ("golf & country club", ["gcc", "golfandcountryclub", "golfcc"]),
    ("golf club", ["golfclub", "gc", "golf"]),
    ("golf course", ["golfcourse", "golf"]),
    ("golf links", ["golflinks", "links"]),
    ("club", ["club", ""]),
]
ABBREV = {"cc": "country club", "g&cc": "golf & country club", "gcc": "golf & country club", "gc": "golf club"}


def normalize_club(text):
    t = re.sub(r"[^a-z0-9& ]", " ", (text or "").lower())
    words = [ABBREV.get(w, w) for w in t.split()]
    return re.sub(r"\s+", " ", " ".join(words)).strip()


def guess_domains(club):
    """Likely website addresses for a club name, most likely first."""
    name = normalize_club(club)
    core, kinds = name, ["club", "golfclub", "cc", ""]
    for phrase, slugs in KIND:
        if name.endswith(" " + phrase) or name == phrase:
            core, kinds = name[: -len(phrase)].strip(), slugs + ["club", ""]
            break
    words = [w for w in core.split() if w not in STOP]
    if not words:
        return []
    base = "".join(words)
    bases = [base, "the" + base] if len(words) > 0 else [base]
    if len(words) > 1:
        bases.append(words[0])
    out = []
    for tld in ("com", "org", "net", "club"):
        for b in bases:
            for k in dict.fromkeys(kinds):
                d = f"{b}{k}.{tld}"
                if d not in out:
                    out.append(d)
    return out[:28]


def _looks_like(club, page_name, html):
    want = [w for w in normalize_club(club).split() if w not in STOP and w not in ("club", "country", "golf")]
    have = normalize_club(page_name + " " + (html or "")[:4000])
    return bool(want) and all(w in have for w in want)


# ─── Flask routes ─────────────────────────────────────────────────────────────

def register_routes(app, *, supabase=None, login_required, get_drive=None, logger=None):
    global log
    if logger:
        log = logger
    files = SupabaseFiles(supabase) if supabase else MemoryFiles()
    lock = threading.Lock()
    state = {"running": False, "done": 0, "total": 0, "started": None, "finished": None, "last": None}
    cache = {"index": None}
    bp = Blueprint("club_logos", __name__, url_prefix="/api/club-logos")

    def load_index():
        if cache["index"] is None:
            raw = files.get(INDEX_PATH)
            try:
                cache["index"] = json.loads(raw) if raw else {}
            except Exception:
                cache["index"] = {}
        return cache["index"]

    def save_index():
        files.put(INDEX_PATH, json.dumps(load_index()).encode(), "application/json")

    def store_result(entry, res):
        domain = entry["domain"]
        idx = load_index()
        row = idx.get(domain, {})
        umb = umbrella_for(domain)
        row.update(
            domain=domain,
            kind=entry.get("kind") or ("company" if umb else "club"),
            brand=entry.get("brand") or (umb or {}).get("brand") or row.get("brand"),
            page=entry.get("page") or row.get("page"),
            listed_name=entry.get("club") or row.get("listed_name") or "",
            status=entry.get("status") or row.get("status") or "",
            name=res.get("name") or row.get("name") or entry.get("club") or "",
            site=res.get("site") or row.get("site"),
            state=res.get("state"),
            candidates=res.get("candidates") or [],
            checked=int(time.time()),
        )
        if res.get("data") and not row.get("approved"):
            ext = {"image/svg+xml": "svg", "image/jpeg": "jpg", "image/webp": "webp"}.get(res["mime"], "png")
            path = f"{PREFIX}{domain}.{ext}"
            files.put(path, res["data"], res["mime"])
            row.update(logo=path, mime=res["mime"], confidence=res["confidence"], why=res.get("why"))
        idx[domain] = row
        return row

    def read_seed():
        if not get_drive:
            return []
        drive = get_drive()
        q = f"name = '{SEED_FILE_NAME}' and trashed = false"
        hits = drive.files().list(q=q, fields="files(id,mimeType)", pageSize=5).execute().get("files", [])
        if not hits:
            hits = drive.files().list(
                q=f"name = '{SEED_FILE_NAME}.csv' and trashed = false", fields="files(id,mimeType)", pageSize=5
            ).execute().get("files", [])
        if not hits:
            return []
        f = hits[0]
        if f["mimeType"] == "application/vnd.google-apps.spreadsheet":
            data = drive.files().export(fileId=f["id"], mimeType="text/csv").execute()
        else:
            data = drive.files().get_media(fileId=f["id"]).execute()
        text = data.decode("utf-8-sig") if isinstance(data, bytes) else data
        return [
            {"domain": r.get("domain", "").strip().lower(), "club": r.get("club", ""), "status": r.get("status", "")}
            for r in csv.DictReader(io.StringIO(text))
            if r.get("domain")
        ]

    # ── Your own artwork beats anything off a website ──
    def match_row(name=None, domain=None):
        idx = load_index()
        if domain and domain.lower() in idx:
            return idx[domain.lower()]
        want = normalize_club(name)
        if not want:
            return None
        for row in idx.values():
            if row.get("kind") == "company":
                continue
            for cand in (row.get("name"), row.get("listed_name")):
                have = normalize_club(cand)
                if have and (have == want or (len(want) > 8 and (want in have or have in want))):
                    return row
        return None

    def put_own(name, data, mime, source, domain=None, status="Customer"):
        """Save a logo from your own files onto the club's row (making one if the club is new)."""
        info = _image_info(data or b"")
        if not info:
            return None
        data, mime = _as_png(data, info[2])
        row = match_row(name, domain)
        if row is None:
            key = (domain or f"own--{slugify(name)}").lower()
            row = {"domain": key, "kind": "club", "listed_name": name, "name": name, "status": status}
            load_index()[key] = row
        if row.get("source") == "upload":
            return row  # a logo you picked by hand on the review page stays
        ext = {"image/svg+xml": "svg", "image/jpeg": "jpg", "image/webp": "webp"}.get(mime, "png")
        path = f"{PREFIX}{row['domain']}.{ext}"
        files.put(path, data, mime)
        row.update(logo=path, mime=mime, state="found", confidence="high", approved=True, source=source,
                   status=row.get("status") or status, checked=int(time.time()))
        if status == "Customer":
            row["status"] = "Customer"
        return row

    def import_portal_logos():
        """Logos clubs uploaded themselves in the Client Portal."""
        if not supabase:
            return 0
        n = 0
        clubs = supabase.table("portal_clubs").select("name,email_domain,logos,primary_logo,status").execute().data or []
        for c in clubs:
            logos = c.get("logos") or []
            if not logos or c.get("status") == "declined":
                continue
            pick = next((l for l in logos if l.get("id") == c.get("primary_logo")), logos[0])
            if "pdf" in (pick.get("mime") or ""):
                continue
            data = files.get(pick["path"])
            if data and put_own(c["name"], data, pick.get("mime"), "client portal", domain=c.get("email_domain")):
                n += 1
        return n

    def import_studio_logos():
        """The logo saved inside each Headcover Studio presentation PDF in the customer's Design folder."""
        if not get_drive:
            return 0
        from pypdf import PdfReader

        drive = get_drive()
        q = ("mimeType = 'application/pdf' and trashed = false and "
             "(name contains 'Headcover Picks' or name contains 'Headcover Designs' or name contains 'Headcover Studio')")
        seen, n, token = set(), 0, None
        while True:
            resp = drive.files().list(q=q, fields="nextPageToken, files(id,name,size)", orderBy="modifiedTime desc",
                                      pageSize=100, pageToken=token).execute()
            for f in resp.get("files", []):
                club = re.split(r"\s+[–-]\s+", f["name"])[0].strip()
                if not club or normalize_club(club) in seen or int(f.get("size") or 0) > 30_000_000:
                    continue
                try:
                    raw = drive.files().get_media(fileId=f["id"]).execute()
                    found = PdfReader(io.BytesIO(raw)).attachments.get("jrco-studio-logo.png")
                except Exception:
                    log.exception("[club-logos] couldn't read %s", f["name"])
                    continue
                if not found:
                    continue
                seen.add(normalize_club(club))
                if put_own(club, found[0], "image/png", "headcover studio"):
                    n += 1
            token = resp.get("nextPageToken")
            if not token:
                return n

    def import_own_logos():
        counts = {}
        for label, fn in (("client portal", import_portal_logos), ("headcover studio", import_studio_logos)):
            try:
                counts[label] = fn()
            except Exception:
                log.exception("[club-logos] %s import failed", label)
                counts[label] = "failed"
        with lock:
            save_index()
            files.put(OWN_MARK, json.dumps({"at": int(time.time()), "counts": counts}).encode(), "application/json")
        return counts

    # ── A plain report in Drive, so progress can be checked without opening the app ──
    def write_report():
        if not get_drive:
            return
        try:
            from googleapiclient.http import MediaIoBaseUpload

            out = io.StringIO()
            w = csv.writer(out)
            w.writerow(["domain", "name", "kind", "brand", "status", "result", "confidence", "approved", "source", "site"])
            for r in sorted(load_index().values(), key=lambda r: (r.get("status") != "Customer", r.get("name") or "")):
                w.writerow([r.get("domain"), r.get("name"), r.get("kind"), r.get("brand") or "", r.get("status"),
                            r.get("state"), r.get("confidence") or "", "yes" if r.get("approved") else "",
                            r.get("source") or "website", r.get("site") or ""])
            media = MediaIoBaseUpload(io.BytesIO(out.getvalue().encode()), mimetype="text/csv", resumable=False)
            drive = get_drive()
            hits = drive.files().list(q=f"name = '{REPORT_NAME}' and trashed = false", fields="files(id)",
                                      pageSize=1).execute().get("files", [])
            if hits:
                drive.files().update(fileId=hits[0]["id"], media_body=media).execute()
            else:
                drive.files().create(body={"name": REPORT_NAME, "mimeType": "text/csv"}, media_body=media,
                                     fields="id").execute()
        except Exception:
            log.exception("[club-logos] report failed")

    # ── Second try: the right website for the club's name, then a logo search ──
    def retry_hard(redo=False):
        """Clubs with no logo yet. First try other likely web addresses for the club's name (the email
        domain isn't always the website). Then, if a search key is set, a logo image search.
        Sites that keep bots out (robots.txt) are left alone throughout."""
        idx = load_index()
        session = requests.Session()
        found, tried = 0, 0
        for row in [r for r in idx.values() if r.get("state") != "found" and r.get("kind") == "club"
                    and not r.get("approved") and (redo or not r.get("guess_tried"))]:
            tried += 1
            name = row.get("name") or row.get("listed_name") or ""
            row["guess_tried"] = True
            for domain in guess_domains(name)[:12]:
                if domain == row["domain"]:
                    continue
                html, _ = _fetch(session, f"https://{domain}/", timeout=6)
                if not html:
                    continue
                soup = BeautifulSoup(html, "lxml")
                title = soup.title.get_text(" ", strip=True) if soup.title else ""
                if not _looks_like(name, title, html):
                    continue
                res = find_logo(domain, session)
                if res.get("state") == "found":
                    with lock:
                        row["page"] = res.get("site")
                        store_result({"domain": row["domain"], "page": res.get("site")}, res)
                    found += 1
                break
        with lock:
            save_index()

        # Site icons from Google's favicon service for anything still missing.
        for row in [r for r in idx.values() if r.get("state") != "found" and not r.get("approved")
                    and "--" not in r["domain"] and (redo or not r.get("icon_tried"))]:
            tried += 1
            row["icon_tried"] = True
            res = site_icon(row["domain"], session)
            if res.get("state") == "found":
                with lock:
                    store_result({"domain": row["domain"]}, res)
                found += 1
            time.sleep(POLITE_DELAY)
        with lock:
            save_index()

        if search_key():
            for row in [r for r in idx.values() if r.get("state") != "found" and r.get("kind") != "company"
                        and not r.get("approved") and (redo or not r.get("search_tried"))]:
                tried += 1
                row["search_tried"] = True
                res = search_logo(row.get("name") or row.get("listed_name") or row["domain"], session)
                if res.get("state") == "found":
                    with lock:
                        store_result({"domain": row["domain"]}, res)
                    found += 1
        with lock:
            save_index()
            files.put(SECOND_MARK, json.dumps({"at": int(time.time()), "tried": tried, "found": found,
                                               "search": bool(search_key())}).encode(), "application/json")
        return {"tried": tried, "found": found}

    def expand_umbrellas(clubs, session):
        """Add every course a management company lists on its own site (e.g. all Invited clubs)."""
        seen_brands, extra = set(), []
        for entry in list(clubs):
            umb = umbrella_for(entry["domain"])
            if not umb or not umb.get("clubs") or umb["brand"] in seen_brands:
                continue
            seen_brands.add(umb["brand"])
            html, final = _fetch(session, umb["clubs"])
            if not html:
                continue
            soup = BeautifulSoup(html, "lxml")
            for a in soup.find_all("a", href=True):
                href = urljoin(final, a["href"]).split("#")[0].split("?")[0]
                if not re.search(umb["link"], urlparse(href).path):
                    continue
                slug = urlparse(href).path.rstrip("/").rsplit("/", 1)[-1]
                key = f"{slugify(umb['brand'])}--{slug}"
                if any(e["domain"] == key for e in extra):
                    continue
                extra.append({
                    "domain": key, "club": a.get_text(" ", strip=True) or slug.replace("-", " ").title(),
                    "status": "Prospect", "kind": "course", "brand": umb["brand"], "page": href,
                })
        state["total"] += len(extra)
        return clubs + extra

    def worker(clubs, redo):
        session = requests.Session()
        try:
            clubs = expand_umbrellas(clubs, session)

            def one(entry):
                if not state["running"]:
                    return
                prev = load_index().get(entry["domain"])
                # Resuming after a restart: anything already checked is skipped (Check all again redoes them).
                if prev and prev.get("checked") and not redo:
                    with lock:
                        state["done"] += 1
                    return
                try:
                    res = find_logo(entry["domain"], requests.Session(), url=entry.get("page"))
                except Exception as exc:
                    log.exception("[club-logos] %s failed", entry["domain"])
                    res = {"state": "error", "error": str(exc)[:200]}
                with lock:
                    store_result(entry, res)
                    state["done"] += 1
                    state["last"] = entry["domain"]
                    if state["done"] % 10 == 0:
                        save_index()
                    if state["done"] % 50 == 0:
                        found = sum(1 for r in load_index().values() if r.get("state") == "found")
                        log.info("[club-logos] progress %s/%s, %s with a logo", state["done"], state["total"], found)
                time.sleep(POLITE_DELAY)  # be polite to club websites

            # Four sites at a time: each is a different club's server, so this is still gentle.
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=WORKERS) as pool:
                list(pool.map(one, clubs))
        finally:
            with lock:
                save_index()
            try:
                if state["running"]:
                    hard = retry_hard(redo)
                    log.info("[club-logos] second try: %s", hard)
            except Exception:
                log.exception("[club-logos] second try failed")
            try:
                counts = import_own_logos()  # your own art goes on top of whatever the websites gave
                idx = load_index()
                log.info("[club-logos] run finished: %s clubs, %s with a logo, %s high confidence, own art %s",
                         len(idx), sum(1 for r in idx.values() if r.get("state") == "found"),
                         sum(1 for r in idx.values() if r.get("confidence") == "high"), counts)
            finally:
                write_report()
                state["running"] = False
                state["finished"] = int(time.time())

    @bp.route("/run", methods=["POST"])
    @login_required
    def run():
        body = request.get_json(silent=True) or {}
        if body.get("stop"):
            state["running"] = False
            return jsonify(ok=True, stopping=True)
        if state["running"]:
            return jsonify(ok=True, already_running=True, **{k: state[k] for k in ("done", "total")})
        clubs = start_run(body.get("clubs"), bool(body.get("redo")))
        if not clubs:
            return jsonify(error=f"No clubs given and no Drive file named '{SEED_FILE_NAME}' found"), 400
        return jsonify(ok=True, total=len(clubs))

    def start_run(clubs=None, redo=False):
        clubs = [c for c in (clubs or read_seed()) if c.get("domain")]
        if not clubs:
            return []
        state.update(running=True, done=0, total=len(clubs), started=int(time.time()), finished=None)
        threading.Thread(target=worker, args=(clubs, redo), daemon=True).start()
        return clubs

    def autorun():
        """After a deploy, build the library by itself if it's still empty (set CLUB_LOGOS_AUTORUN=0 to stop)."""
        time.sleep(90)
        try:
            if state["running"]:
                return
            seed = read_seed()
            idx = load_index()
            if any(c["domain"] not in idx for c in seed):
                # First run, or a run cut short by a deploy: pick up where it stopped (found logos are skipped).
                clubs = start_run(seed)  # imports your own logos and writes the report when it finishes
                log.info("[club-logos] autorun started for %s clubs", len(clubs))
            elif not files.get(SECOND_MARK) or not files.get(OWN_MARK):
                state.update(running=True, done=0, total=0, started=int(time.time()), finished=None)
                try:
                    if not files.get(SECOND_MARK):
                        log.info("[club-logos] second try: %s", retry_hard())
                    import_own_logos()
                    write_report()
                finally:
                    state["running"] = False
                    state["finished"] = int(time.time())
        except Exception:
            log.exception("[club-logos] autorun failed")

    @bp.route("/import-own", methods=["POST"])
    @login_required
    def import_own():
        if state["running"]:
            return jsonify(error="The logo finder is running; your own logos go on when it finishes."), 409
        counts = import_own_logos()
        write_report()
        return jsonify(ok=True, imported=counts)

    @bp.route("/status")
    @login_required
    def status():
        idx = load_index()
        counts = {}
        for row in idx.values():
            key = row.get("state") if row.get("state") != "found" else f"found_{row.get('confidence')}"
            counts[key] = counts.get(key, 0) + 1
        return jsonify(**state, library=len(idx), counts=counts)

    @bp.route("/library")
    @login_required
    def library():
        rows = [
            {k: v for k, v in r.items() if k != "candidates"}
            | {"logo_url": f"/api/club-logos/logo/{r['domain']}" if r.get("logo") else None,
               "candidate_count": len(r.get("candidates") or [])}
            for r in load_index().values()
        ]
        rows.sort(key=lambda r: (r.get("status") != "Customer", r.get("name") or r["domain"]))
        return jsonify(clubs=rows)

    @bp.route("/logo/<domain>")
    @login_required
    def logo(domain):
        row = load_index().get(domain.lower())
        if not row or not row.get("logo"):
            return jsonify(error="no logo"), 404
        data = files.get(row["logo"])
        if not data:
            return jsonify(error="missing file"), 404
        return Response(data, mimetype=row.get("mime") or "image/png", headers={"Cache-Control": "private, max-age=86400"})

    @bp.route("/lookup", methods=["POST"])
    @login_required
    def lookup():
        """Badge says a club we don't have: match the library first, then try likely websites."""
        body = request.get_json(silent=True) or {}
        club = (body.get("club") or "").strip()
        if not club:
            return jsonify(error="club required"), 400
        want = normalize_club(club)
        public = lambda r: {k: v for k, v in r.items() if k != "candidates"} | {
            "logo_url": f"/api/club-logos/logo/{r['domain']}" if r.get("logo") else None
        }
        for row in load_index().values():
            if row.get("kind") == "company":
                continue  # a company's own entry is never the answer for a course
            if want and want in (normalize_club(row.get("name")), normalize_club(row.get("listed_name"))):
                return jsonify(match="library", club=public(row))
        session = requests.Session()

        # Someone from Troon, Invited, TPC...: try the company's own page for that course first.
        email_domain = (body.get("email") or "").rsplit("@", 1)[-1].lower()
        umb = umbrella_for(email_domain) or next(
            (u for u in UMBRELLAS.values() if u.get("page") and normalize_club(u["brand"]) in want.split()), None
        )
        if umb and umb.get("page"):
            core = re.sub(r"^(tpc|the)\s+", "", want)
            for slug in dict.fromkeys([slugify(core), slugify(want)]):
                page = umb["page"].format(slug=slug)
                res = find_logo(email_domain or "course", session, url=page)
                if res.get("state") == "found" and _looks_like(club, res.get("name", ""), ""):
                    key = f"{slugify(umb['brand'])}--{slug}"
                    entry = {"domain": key, "club": club, "status": "Found at show", "kind": "course",
                             "brand": umb["brand"], "page": page}
                    with lock:
                        row = store_result(entry, res)
                        save_index()
                    return jsonify(match="company page", club=public(row))

        # Check the likely addresses side by side so a badge lookup takes seconds, not minutes.
        from concurrent.futures import ThreadPoolExecutor

        guesses = guess_domains(club)

        def probe(domain):
            html, _ = _fetch(session, f"https://{domain}/", timeout=5)
            if not html:
                return False
            soup = BeautifulSoup(html, "lxml")
            title = soup.title.get_text(" ", strip=True) if soup.title else ""
            return _looks_like(club, title, html)

        with ThreadPoolExecutor(max_workers=8) as pool:
            hits = list(pool.map(probe, guesses))
        for domain, ok in zip(guesses, hits):
            if not ok:
                continue
            res = find_logo(domain, session)
            with lock:
                row = store_result({"domain": domain, "club": club, "status": "Found at show"}, res)
                save_index()
            return jsonify(match="web", club={k: v for k, v in row.items() if k != "candidates"} | {"logo_url": f"/api/club-logos/logo/{domain}" if row.get("logo") else None})
        res = search_logo(club, session)
        if res.get("state") == "found":
            key = f"search--{slugify(club)}"
            with lock:
                row = store_result({"domain": key, "club": club, "status": "Found at show", "kind": "club"}, res)
                save_index()
            return jsonify(match="search", club={k: v for k, v in row.items() if k != "candidates"}
                           | {"logo_url": f"/api/club-logos/logo/{key}"})
        return jsonify(match=None, tried=guess_domains(club)[:8]), 404

    @bp.route("/review", methods=["POST"])
    @login_required
    def review():
        """{domain, approve: true} | {domain, candidate: n} | {domain, name} | multipart upload 'file'."""
        body = request.get_json(silent=True) or request.form.to_dict()
        domain = (body.get("domain") or "").lower()
        idx = load_index()
        row = idx.get(domain)
        if not row:
            return jsonify(error="unknown club"), 404
        with lock:
            if body.get("name"):
                row["name"] = body["name"].strip()
            upload = request.files.get("file")
            if upload or body.get("candidate") not in (None, ""):
                if upload:
                    data = upload.read()
                else:
                    cand = row["candidates"][int(body["candidate"])]
                    data, _ = _fetch(requests.Session(), cand["url"], binary=True)
                if upload and data and (data.startswith(b"%PDF") or data.startswith(b"%!PS") or b"%PDF-" in data[:4096]):
                    try:   # a PDF or Illustrator logo: the picture on a clear background
                        from vector_logo import logo_png
                        data = logo_png(data)
                    except ValueError as e:
                        return jsonify(error=str(e)), 400
                    except Exception:
                        return jsonify(error="That PDF couldn't be read."), 400
                info = _image_info(data or b"")
                if not info:
                    return jsonify(error="not an image"), 400
                data, mime = _as_png(data, info[2])
                ext = {"image/svg+xml": "svg", "image/jpeg": "jpg", "image/webp": "webp"}.get(mime, "png")
                row.update(logo=f"{PREFIX}{domain}.{ext}", mime=mime, state="found", confidence="high",
                           source="upload" if upload else "website")
                files.put(row["logo"], data, mime)
            if body.get("approve") in (True, "true", "1"):
                row["approved"] = True
                row["confidence"] = "high"
            save_index()
        return jsonify(ok=True, club={k: v for k, v in row.items() if k != "candidates"})

    app.register_blueprint(bp)
    if supabase and os.environ.get("CLUB_LOGOS_AUTORUN", "1") != "0":
        threading.Thread(target=autorun, daemon=True).start()
    return bp
