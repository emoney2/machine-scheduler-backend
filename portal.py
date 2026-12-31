"""
JR & Co. Client Portal (jrclientportal.com): club accounts, sign-in links, sign-up questions, approvals.

One account per club (portal_clubs), as many people under it as the club needs (portal_members).
The club owns its designs, logos and history; people come and go.

Sign-in has no passwords: a person types their email and gets a link plus a 6-digit code. The
session is a signed token sent as `Authorization: Portal <token>` (never collides with the shop
app's Bearer token). It lasts a week on that device; after that they sign in again.

Privacy of the client list: customers never search or see other clubs. A new person types their
club's name and town; the server matches it quietly (portal clubs first, then the Directory sheet)
and every answer looks the same to them ("we'll confirm you"). Justin sees the match and decides.

Account details are the same fields as jrcogolf.com/pages/wholesale-account-set-up and are sent to
the same Google script, so the club lands in the Directory exactly as it does from the website.

Customer routes (all under /api/portal):
  POST auth/start           {email}                 send the sign-in link + code
  POST auth/verify          {token} | {email, code} -> {session, me}
  GET  me                                           who am I, my club, what's next
  POST profile              about you (every person)
  POST club/claim           your club: name + town, account details, logos, interests -> Justin
  POST club/update          club details edits
  POST club/logo            add a logo (base64)       POST club/logo/primary {logoId}
  GET  logo/<club>/<logo>?t= the logo image (signed link, so <img> tags work)
  GET  club/members         the club's people
  POST club/invite          {email} anyone at the club can add a coworker
  POST club/remove          {memberId}

Justin's side (admin login): admin/inbox, admin/decide, admin/clubs, admin/member/remove,
admin/sweep, and GET /portal-decide/<t> (one-tap approve/decline from the alert email).

Storage: Supabase tables from portal_schema.sql and the private "portal-logos" bucket.
Tests use MemoryStore.
"""
from __future__ import annotations

import base64
import datetime as _dt
import difflib
import hashlib
import hmac
import html
import logging
import os
import re
import secrets
import smtplib
import threading
import time
import urllib.parse
import urllib.request
import uuid
from collections import OrderedDict
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from flask import Blueprint, Response, jsonify, request
from itsdangerous import BadSignature, SignatureExpired, URLSafeSerializer, URLSafeTimedSerializer

log = logging.getLogger("portal")

NAME = "JR & Co. Client Portal"
SESSION_DAYS = 7
LINK_MINUTES = 20
CODE_TRIES = 5
INACTIVE_DAYS = 182
DECISION_LINK_DAYS = 14
LOGO_LINK_HOURS = 24
MAX_LOGO_BYTES = 8 * 1024 * 1024
MAX_LOGOS = 12
MAX_TAX_FILE_BYTES = int(4.5 * 1024 * 1024)
PICTURE_BUCKET = "portal-pictures"
LOGO_BUCKET = "portal-logos"
LOGO_TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/svg+xml": "svg", "image/webp": "webp",
              "application/pdf": "pdf"}
# Same Google script the website's wholesale account form posts to (adds the club to the Directory).
WHOLESALE_FORM_URL = (os.environ.get("WHOLESALE_FORM_URL") or
                      "https://script.google.com/macros/s/AKfycbyokO_aAsKTzCXYDrcNM9Xpu06CcqkJ0Yxcgo0JObxZS92_-RvcBCIG4yrqVmwqIaRqOg/exec")

ROLES = ["Director of Golf", "Head Pro", "Assistant Pro", "Merchandiser / Buyer", "GM", "Other"]
MANAGER_ROLES = {"Director of Golf", "Head Pro", "GM"}
CLUB_TYPES = ["Private", "Public / daily fee", "Resort", "Semi-private", "Municipal"]
HOLES = ["9", "18", "27", "36+"]
# The Studio's products in the order a club thinks about them (woods, then putters, then the rest).
STUDIO_PRODUCT_ORDER = ["Driver", "Fairway", "Hybrid", "Utility", "Blade", "Long Neck Blade", "Mallet", "Mid Mallet",
                        "Center Shaft Mallet", "Center Shafted Mallet", "Round Mallet", "DF3 Mallet", "Barrel", "Barrel Fairway",
                        "Alignment Stick Cover", "Zipper Pouch", "Valuables Pouch", "Range Finder Case", "Yardage Book Holder", "Scorecard Holder",
                        "Wine Tote", "Printed Towel"]
PRODUCTS = ["Driver", "Fairway", "Hybrid", "Blade Putter", "Mallet Putter", "Mid Mallet", "Center Shaft Mallet",
            "DF3 Mallet", "Barrel", "Alignment Stick Cover", "Zipper Pouch", "Valuables Pouch", "Wine Tote",
            "Yardage Book Holder", "Towels", "Needlepoint Belts"]
SEASONS = ["Spring open", "Member-guest", "Summer", "Holiday", "Year-round"]
HEARD_FROM = ["Rep", "Another club", "Trade show", "Instagram", "Email", "Search", "Other"]
PAYMENT = {"mail_check": "Mail a check", "bank": "Pay with bank (ACH / wire)", "credit_card": "Pay with credit card"}
STATES = set("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM "
             "NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split())

FREE_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "ymail.com", "hotmail.com", "outlook.com",
    "live.com", "msn.com", "icloud.com", "me.com", "mac.com", "aol.com", "comcast.net",
    "att.net", "sbcglobal.net", "bellsouth.net", "verizon.net", "charter.net", "cox.net",
    "protonmail.com", "proton.me", "gmx.com", "mail.com", "zoho.com", "yandex.com",
}

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")


def now() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc)


def iso(dt: _dt.datetime | None = None) -> str:
    return (dt or now()).isoformat()


def parse_iso(v) -> _dt.datetime | None:
    if not v:
        return None
    try:
        d = _dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=_dt.timezone.utc)
    except Exception:
        return None


def _parse_date(v):
    """Sheet dates: serial numbers, 11/30/2026, 2026-11-30, 11/30/26 ... -> 'YYYY-MM-DD' or None."""
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)) or re.fullmatch(r"\d{5}(\.\d+)?", str(v).strip()):
        try:
            return (_dt.date(1899, 12, 30) + _dt.timedelta(days=int(float(v)))).isoformat()
        except Exception:
            return None
    t = str(v).strip().split(" ")[0]
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%m-%d-%Y", "%b %d, %Y"):
        try:
            return _dt.datetime.strptime(t if fmt != "%b %d, %Y" else str(v).strip(), fmt).date().isoformat()
        except Exception:
            continue
    return None


def norm_email(v) -> str:
    e = str(v or "").strip().lower()
    return e if EMAIL_RE.match(e) else ""


def emails_in(*vals) -> list:
    """Every valid address in one or more sheet cells ('a@x.com, b@x.com' counts as two), in order, no repeats."""
    out = []
    for v in vals:
        for part in re.split(r"[,;\s/]+", str(v or "")):
            e = norm_email(part)
            if e and e not in out:
                out.append(e)
    return out


def email_domain(email: str) -> str:
    return email.rsplit("@", 1)[-1] if "@" in email else ""


def is_club_domain(domain: str) -> bool:
    return bool(domain) and domain not in FREE_DOMAINS


def norm_phone(v) -> str:
    d = re.sub(r"\D", "", str(v or ""))
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    return d if len(d) == 10 else ""


_CLUB_WORDS = [
    (r"\bg\s*&\s*c\.?\s*c\b|\bg\s*and\s*cc\b", "golf and country club"),
    (r"\bg\.?\s*c\.?\b", "golf club"),
    (r"\bc\.?\s*c\.?\b", "country club"),
    (r"\bc\.?\s*c\b", "country club"),
    (r"&", " and "),
    (r"\bthe\b", " "),
    (r"\bclub\b", " club "),
]


def club_key(name: str) -> str:
    """'The Peachtree G.C.' and 'peachtree golf club' -> same key."""
    n = " " + str(name or "").lower() + " "
    for pat, rep in _CLUB_WORDS:
        n = re.sub(pat, rep, n)
    return re.sub(r"[^a-z0-9]+", "", n)


def club_core(name: str) -> str:
    """Key without the generic words, for fuzzy matching ('peachtree')."""
    k = club_key(name)
    for w in ("golfandcountryclub", "countryclub", "golfclub", "golfcourse", "club", "golf", "and"):
        k = k.replace(w, "")
    return k


def names_match(a: str, b: str) -> bool:
    ka, kb = club_key(a), club_key(b)
    if not ka or not kb:
        return False
    if ka == kb:
        return True
    ca, cb = club_core(a), club_core(b)
    if len(ca) >= 4 and ca == cb:
        return True
    return difflib.SequenceMatcher(None, ka, kb).ratio() >= 0.9


def sha(v: str) -> str:
    return hashlib.sha256(v.encode()).hexdigest()


def pick(value, allowed, multi=False):
    if multi:
        vals = value if isinstance(value, list) else []
        return [v for v in allowed if v in vals]
    return value if value in allowed else ""


def clean(v, n=200) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


def decode_b64(data: str, limit: int) -> bytes:
    raw = str(data or "")
    if "," in raw[:80] and raw.startswith("data:"):
        raw = raw.split(",", 1)[1]
    try:
        out = base64.b64decode(raw, validate=False)
    except Exception:
        raise PortalError("That file couldn't be read. Try a PNG, JPG or PDF.")
    if len(out) > limit:
        raise PortalError(f"That file is too big. Keep it under {limit // (1024 * 1024)} MB.")
    return out


# ─── Storage ──────────────────────────────────────────────────────────────────

class MemoryStore:
    """Same calls as SupabaseStore; used by the tests."""

    def __init__(self):
        self.t: dict[str, list[dict]] = {}
        self.files: dict[str, tuple[bytes, str]] = {}

    def insert(self, table, row):
        row = dict(row)
        row.setdefault("id", str(uuid.uuid4()))
        row.setdefault("created_at", iso())
        self.t.setdefault(table, []).append(row)
        return dict(row)

    def find(self, table, **eq):
        return [dict(r) for r in self.t.get(table, []) if all(r.get(k) == v for k, v in eq.items())]

    def get(self, table, **eq):
        rows = self.find(table, **eq)
        return rows[0] if rows else None

    def update(self, table, row_id, fields):
        for r in self.t.get(table, []):
            if r["id"] == row_id:
                r.update(fields)
                return dict(r)
        return None

    def put_file(self, path, data, mime):
        self.files[path] = (data, mime)

    def get_file(self, path):
        return self.files.get(path, (None, None))

    def upsert(self, table, row, key):
        for r in self.t.get(table, []):
            if r.get(key) == row.get(key):
                r.update(row)
                return dict(r)
        return self.insert(table, row)

    def all(self, table):
        return self.find(table)

    def put_public(self, path, data, mime):
        self.files["public/" + path] = (data, mime)
        return f"https://cdn.example/{path}"


class SupabaseStore:
    def __init__(self, client):
        self.c = client

    def insert(self, table, row):
        data = self.c.table(table).insert(row).execute().data
        return data[0] if data else None

    def find(self, table, **eq):
        q = self.c.table(table).select("*")
        for k, v in eq.items():
            q = q.is_(k, "null") if v is None else q.eq(k, v)
        return q.execute().data or []

    def get(self, table, **eq):
        rows = self.find(table, **eq)
        return rows[0] if rows else None

    def update(self, table, row_id, fields):
        data = self.c.table(table).update(fields).eq("id", row_id).execute().data
        return data[0] if data else None

    def put_file(self, path, data, mime):
        self.c.storage.from_(LOGO_BUCKET).upload(path, data, {"content-type": mime, "upsert": "true"})

    def upsert(self, table, row, key):
        data = self.c.table(table).upsert(row, on_conflict=key).execute().data
        return data[0] if data else None

    def all(self, table):
        out, start = [], 0
        while True:
            rows = self.c.table(table).select("*").range(start, start + 999).execute().data or []
            out += rows
            if len(rows) < 1000:
                return out
            start += 1000

    def put_public(self, path, data, mime):
        """Customer-facing pictures (3D renders only) go in a public bucket under an unguessable name, so the
        browser gets them straight from Supabase's image network instead of through this small server."""
        self.c.storage.from_(PICTURE_BUCKET).upload(path, data, {"content-type": mime, "upsert": "true",
                                                                 "cache-control": "86400"})
        return self.c.storage.from_(PICTURE_BUCKET).get_public_url(path).rstrip("?")

    def get_file(self, path):
        try:
            return self.c.storage.from_(LOGO_BUCKET).download(path), None
        except Exception:
            log.exception("[portal] logo download failed: %s", path)
            return None, None


# ─── Email ────────────────────────────────────────────────────────────────────

def smtp_send(to_email: str, subject: str, html_body: str, text_body: str, cc=None) -> bool:
    host = (os.environ.get("SMTP_HOST") or "").strip()
    user = (os.environ.get("SMTP_USER") or "").strip()
    pw = (os.environ.get("SMTP_PASSWORD") or "").strip()
    port = int(os.environ.get("SMTP_PORT") or "587")
    sender = (os.environ.get("PORTAL_FROM_EMAIL") or os.environ.get("DESIGN_CONFIRMATION_FROM_EMAIL") or user).strip()
    # the portal's own Google login (info@jrcogolf.com): club mail filters know jrcogolf.com. Used only once both the
    # login and its app password are set; until then the shared account above keeps sending. Other emails don't change.
    p_user = (os.environ.get("PORTAL_SMTP_USER") or "").strip()
    p_pw = (os.environ.get("PORTAL_SMTP_PASSWORD") or "").replace(" ", "").strip()
    if p_user and p_pw:
        host, port, user, pw, sender = "smtp.gmail.com", 587, p_user, p_pw, p_user   # info@ is a Google login
    if not (host and user and pw and to_email):
        log.warning("[portal] SMTP not configured; email to %s not sent: %s", to_email, subject)
        return False
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"JR & Co. <{sender}>"
    msg["To"] = to_email
    cc = [c for c in ([cc] if isinstance(cc, str) else (cc or [])) if c and c.lower() != to_email.lower()]
    if cc:
        msg["Cc"] = ", ".join(cc)
    msg.attach(MIMEText(text_body, "plain"))
    msg.attach(MIMEText(html_body, "html"))
    try:
        with smtplib.SMTP(host, port, timeout=20) as s:
            s.starttls()
            s.login(user, pw)
            s.sendmail(sender, [to_email] + cc, msg.as_string())
        return True
    except Exception:
        log.exception("[portal] email to %s failed", to_email)
        return False


def portal_sender() -> str:
    """The address portal emails actually go out from (same choice smtp_send makes)."""
    p_user = (os.environ.get("PORTAL_SMTP_USER") or "").strip()
    p_pw = (os.environ.get("PORTAL_SMTP_PASSWORD") or "").replace(" ", "").strip()
    if p_user and p_pw:
        return p_user.lower()
    user = (os.environ.get("SMTP_USER") or "").strip()
    return (os.environ.get("PORTAL_FROM_EMAIL") or os.environ.get("DESIGN_CONFIRMATION_FROM_EMAIL") or user).strip().lower()


SIGNATURE_LINKS = [
    ("www.jrcogolf.com", "https://www.jrcogolf.com"),
    ("Instagram", "https://www.instagram.com/jrcogolf/"),
    ("Book PGA Show Appointment",
     "https://apptbook.onrender.com/?event=36de4ba4-8af1-47d5-82fa-a2fe15db20a2&ref=9fe40494d07e4664ab6a7e9eff04703a"),
    ("JR & Co. Catalog", "https://jrcogolf.com/pages/wholesale-catalog"),
]


def email_signature(sender: str = None) -> dict:
    """Sign-off that matches who it comes from: the shared info@ inbox signs as the team, Justin's own address as
    Justin. Justin's signature links go under it either way. Returns {"text", "html"}."""
    sender = (portal_sender() if sender is None else sender or "").lower()
    if sender.startswith("info@"):
        lines = ["Thanks,", "The JR & Co. Team", "678.294.5350"]
    else:
        lines = ["Thanks,", "Justin Eckard", "JR & Co.", "678.294.5350"]
    text = "\n".join(lines) + "\n\n" + "\n".join(f"{label}: {url}" for label, url in SIGNATURE_LINKS)
    links = "<br>".join(f'<a href="{html.escape(url)}" style="color:#000">{html.escape(label)}</a>'
                        for label, url in SIGNATURE_LINKS)
    body = "<br>".join(html.escape(x) for x in lines)
    return {"text": text, "html": para(body) + f'<p style="line-height:1.6;margin:0 0 14px;font-size:14px">{links}</p>'}


def email_shell(title: str, inner: str, logo_url: str = "") -> str:
    """Every portal email: black band with the white JR & Co. logo, white card, same footer."""
    logo = (f'<img src="{html.escape(logo_url)}" alt="JR &amp; Co." width="64" height="74" '
            f'style="display:block;border:0;width:64px;height:auto">') if logo_url else \
        '<span style="color:#fff;font-size:22px;font-family:Georgia,serif;font-style:italic">JR &amp; Co.</span>'
    # bgcolor attributes as well as styles: Outlook and some mail apps drop the styles, and the logo is white
    return f"""<!doctype html><html><head><meta name="color-scheme" content="light"><meta name="supported-color-schemes" content="light"></head>
<body style="margin:0;background:#ededeb;font-family:Helvetica,Arial,sans-serif;color:#111" bgcolor="#ededeb">
<table role="presentation" width="100%" cellspacing="0" cellpadding="0" bgcolor="#ededeb" style="background:#ededeb"><tr><td align="center" style="padding:0">
<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:560px">
<tr><td bgcolor="#000000" style="background:#000;padding:22px 28px">{logo}</td></tr>
<tr><td bgcolor="#ffffff" style="background:#fff;padding:32px 28px 30px">
<h1 style="font-size:22px;font-weight:600;margin:0 0 16px;letter-spacing:.2px">{html.escape(title)}</h1>{inner}</td></tr>
<tr><td style="padding:18px 28px 32px;font-size:12px;color:#666">{html.escape(NAME)} &middot; jrclientportal.com</td></tr>
</table></td></tr></table></body></html>"""


def button(href: str, label: str, dark=True) -> str:
    """A button that shows as a solid button everywhere (Outlook too): the colour sits on a table cell, not just the link."""
    bg, fg = ("#000000", "#ffffff") if dark else ("#ffffff", "#000000")
    return (f'<table role="presentation" cellspacing="0" cellpadding="0" style="display:inline-table;margin:6px 8px 6px 0;border-collapse:separate">'
            f'<tr><td bgcolor="{bg}" style="background:{bg};border:1.5px solid #000000">'
            f'<a href="{html.escape(href)}" style="display:inline-block;background:{bg};color:{fg};text-decoration:none;'
            f'padding:12px 22px;font-weight:600;font-size:14px;letter-spacing:.4px;font-family:Helvetica,Arial,sans-serif">'
            f'<span style="color:{fg}">{html.escape(label)}</span></a></td></tr></table>')


def para(text: str) -> str:
    return f'<p style="line-height:1.55;margin:0 0 14px;font-size:15px">{text}</p>'


# ─── Portal core (no Flask) ───────────────────────────────────────────────────

class PortalError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


class Portal:
    def __init__(self, store, secret: str, portal_url: str, admin_url: str, api_url: str,
                 admin_email: str, send=smtp_send, read_directory=None, submit_account=None, sync_customer=None,
                 studio=None, read_orders=None, signin_send=None):
        self.s = store
        # Sign in codes go out as a plain note from Justin's own mailbox (club mail filters already know it and
        # quietly drop "sign in code" emails from a new address). signin_send(to, subject, text) -> bool.
        self.signin_send = signin_send
        self.read_orders = read_orders
        self.portal_url = portal_url.rstrip("/")
        self.admin_url = admin_url.rstrip("/")
        self.api_url = api_url.rstrip("/")
        self.admin_email = admin_email
        self.send = send
        self.read_directory = read_directory
        self.submit_account = submit_account or post_wholesale_form
        self.sync_customer = sync_customer
        self.studio = studio   # studio_link.StudioLink: the Headcover Studio sessions in Drive
        self.reps = None       # rep_portal.RepDesk: sales reps' own login (set by register_routes)
        self.file_ser = URLSafeTimedSerializer(secret, salt="jrco-portal-design-file")
        # Pictures get links that stay the same from visit to visit, so the browser keeps them (fast pages).
        self.pic_ser = URLSafeSerializer(secret, salt="jrco-portal-picture")
        self.secret = secret
        self.logo_url = f"{self.portal_url}/brand/jr-logo-white-128.png"
        self.session_ser = URLSafeTimedSerializer(secret, salt="jrco-portal-session")
        self.link_ser = URLSafeTimedSerializer(secret, salt="jrco-portal-decision")
        self.logo_ser = URLSafeTimedSerializer(secret, salt="jrco-portal-logo")
        self._throttle: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def mail(self, to, subject, title, inner, text, cc=None):
        if cc:   # only passed when there is one (other senders take four arguments)
            return self.send(to, subject, email_shell(title, inner, self.logo_url), text, cc=cc)
        return self.send(to, subject, email_shell(title, inner, self.logo_url), text)

    def signed_mail(self, to, subject, title, inner, text, cc=None):
        """A customer email with the sign-off that matches the sending address, and Justin's signature links."""
        sig = email_signature()
        return self.mail(to, subject, title, inner + sig["html"], f"{text}\n\n{sig['text']}", cc=cc)

    # ── sign-in ──
    def start_signin(self, raw_email: str) -> None:
        email = norm_email(raw_email)
        if not email:
            raise PortalError("Enter a valid email address.")
        with self._lock:
            hits = [t for t in self._throttle.get(email, []) if time.time() - t < 3600]
            if hits and time.time() - hits[-1] < 30:
                raise PortalError("We just sent you a link. Give it a minute, then check your spam folder.", 429)
            if len(hits) >= 6:
                raise PortalError("Too many sign in emails this hour. Try again later.", 429)
            self._throttle[email] = hits + [time.time()]
        token = secrets.token_urlsafe(32)
        code = f"{secrets.randbelow(1_000_000):06d}"
        self.s.insert("portal_login_codes", {
            "email": email, "token_hash": sha(token), "code_hash": sha(email + ":" + code),
            "expires_at": iso(now() + _dt.timedelta(minutes=LINK_MINUTES)), "tries": 0,
        })
        link = f"{self.portal_url}/verify?t={token}"
        subject = "Your JR & Co. Client Portal sign in"
        body = (f"Hi,\n\nHere is your code for the JR & Co. Client Portal: {code}\n\n"
                f"Type it on the sign in screen, or open this link to sign in:\n{link}\n\n"
                f"It works for {LINK_MINUTES} minutes.\n\nThanks,\n")
        if self.signin_send:
            try:
                if self.signin_send(email, subject, body + "Justin Eckard\nJR & Co.\n678.294.5350"):
                    return
            except Exception:
                log.exception("[portal] sign in note to %s failed; sending from the portal address instead", email)
        # Same plain note from the portal address: no big button, no code in the subject (filters read those as phishing)
        text = body + "The JR & Co. Team\n678.294.5350"
        html_note = "".join(f'<p style="margin:0 0 12px">{html.escape(p).replace(chr(10), "<br>")}</p>'
                            for p in text.split("\n\n"))
        self.send(email, subject, f'<div style="font-family:Arial,sans-serif;font-size:15px;color:#111">{html_note}</div>', text)

    def day_link(self, raw_email: str, hours: int = 24) -> dict:
        """Justin's sign-in link for one customer that works all day, for clubs whose email holds the code notes.
        Nothing is emailed: Justin pastes it into his own email thread with them."""
        email = norm_email(raw_email)
        if not email:
            raise PortalError("Enter a valid email address.")
        hours = max(1, min(int(hours or 24), 72))
        token = secrets.token_urlsafe(32)
        expires = now() + _dt.timedelta(hours=hours)
        self.s.insert("portal_login_codes", {
            "email": email, "token_hash": sha(token), "code_hash": sha(email + ":day-link:" + secrets.token_hex(8)),
            "expires_at": iso(expires), "tries": 0,
        })
        return {"url": f"{self.portal_url}/verify?t={token}", "expiresAt": iso(expires)}

    def verify(self, token: str = "", email: str = "", code: str = "") -> dict:
        row = None
        if token:
            row = self.s.get("portal_login_codes", token_hash=sha(token))
        else:
            email = norm_email(email)
            code = re.sub(r"\D", "", str(code or ""))
            # any code from the last 20 minutes works, not just the newest (a second email doesn't break the first)
            all_rows = self.s.find("portal_login_codes", email=email)
            live = [r for r in all_rows if not r.get("used_at") and (parse_iso(r["expires_at"]) or now()) >= now()]
            live.sort(key=lambda r: r.get("created_at") or "")
            row = next((r for r in live if r["code_hash"] == sha(email + ":" + code)), None)
            if row and (row.get("tries") or 0) >= CODE_TRIES:
                raise PortalError("Too many wrong codes. Ask for a new email.", 429)
            if not row:
                if live:
                    newest = live[-1]
                    if (newest.get("tries") or 0) >= CODE_TRIES:
                        raise PortalError("Too many wrong codes. Ask for a new email.", 429)
                    self.s.update("portal_login_codes", newest["id"], {"tries": (newest.get("tries") or 0) + 1})
                    raise PortalError("That code doesn't match. Use the code in the newest email.")
                if any(r["code_hash"] == sha(email + ":" + code) for r in all_rows):
                    raise PortalError("That code ran out (codes work for 20 minutes). Tap Back and ask for a new one.")
                raise PortalError("That code doesn't match. Tap Back and ask for a new one.")
        if not row or row.get("used_at") or (parse_iso(row["expires_at"]) or now()) < now():
            raise PortalError("That sign in link ran out or was already used. Ask for a new one.")
        self.s.update("portal_login_codes", row["id"], {"used_at": iso()})
        member = self._member_for_signin(row["email"])
        return {"session": self.session_for(member), "me": self.me(member)}

    def _member_for_signin(self, email: str) -> dict:
        m = self._active_or_latest(email)
        if m:
            if m["status"] == "removed":
                m = self.s.insert("portal_members", {"email": email, "status": "new", "session_version": 1})
            fields = {"last_login_at": iso()}
            if m["status"] == "invited":
                fields["status"] = "active"
                club = self.s.get("portal_clubs", id=m.get("club_id")) if m.get("club_id") else None
                if club:
                    self._alert("new_member", club, m, {"how": "accepted an invite"})
            if m.get("inactive_flagged_at"):
                fields["inactive_flagged_at"] = None
            return self.s.update("portal_members", m["id"], fields) or {**m, **fields}
        m = self.s.insert("portal_members", {"email": email, "status": "new", "session_version": 1,
                                             "last_login_at": iso()})
        club = self._club_for_domain(email_domain(email))
        if club:
            m = self.s.update("portal_members", m["id"], {"club_id": club["id"], "status": "active",
                                                          "joined_via": "domain"}) or m
            self._alert("new_member", club, m, {"how": "club email address"})
        return m

    def _active_or_latest(self, email):
        rows = self.s.find("portal_members", email=email)
        if not rows:
            return None
        live = [r for r in rows if r["status"] != "removed"]
        rows = live or rows
        rows.sort(key=lambda r: r.get("created_at") or "")
        return rows[-1]

    def _club_for_domain(self, domain):
        if not is_club_domain(domain):
            return None
        return self.s.get("portal_clubs", email_domain=domain, status="approved")

    def session_for(self, member) -> str:
        return self.session_ser.dumps({"m": member["id"], "v": member.get("session_version") or 1})

    def member_from_session(self, raw: str) -> dict:
        try:
            data = self.session_ser.loads(raw or "", max_age=SESSION_DAYS * 86400)
        except (BadSignature, SignatureExpired):
            raise PortalError("Please sign in again.", 401)
        if data.get("rep_preview"):
            return self._rep_preview_member(data)
        if data.get("preview"):
            return self._preview_member(data)
        m = self.s.get("portal_members", id=data.get("m"))
        if not m or m["status"] == "removed" or (m.get("session_version") or 1) != data.get("v"):
            raise PortalError("Please sign in again.", 401)
        last = parse_iso(m.get("last_seen_at"))
        if not last or now() - last > _dt.timedelta(hours=6):
            self.s.update("portal_members", m["id"], {"last_seen_at": iso()})
            if m.get("inactive_flagged_at"):
                self.s.update("portal_members", m["id"], {"inactive_flagged_at": None})
        return m

    # ── Justin's read-only preview of a club's portal ──
    PREVIEW_MINUTES = 120

    def preview_link(self, club_id) -> str:
        club = self.s.get("portal_clubs", id=club_id)
        if not club or club["status"] != "approved":
            raise PortalError("Only approved clubs can be previewed.", 404)
        token = self.session_ser.dumps({"preview": club["id"], "t": int(time.time())})
        # In the #fragment so it never lands in server logs.
        return f"{self.portal_url}/#preview={token}"

    def rep_preview_link(self, rep_name) -> str:
        """Justin's read-only look at a sales rep's portal: exactly the rep's pages, nothing saves."""
        want = str(rep_name or "").strip().lower()
        rep = next((r for r in (self.reps.reps() if self.reps else []) if r["name"].strip().lower() == want), None)
        if not rep:
            raise PortalError("That rep isn't on the Sales Rep tab.", 404)
        token = self.session_ser.dumps({"rep_preview": rep["name"], "t": int(time.time())})
        return f"{self.portal_url}/#preview={token}"

    def _rep_preview_member(self, data) -> dict:
        if time.time() - int(data.get("t") or 0) > self.PREVIEW_MINUTES * 60:
            raise PortalError("This preview has ended. Open it again from the Client Portal page.", 401)
        name = str(data.get("rep_preview") or "")
        return {"id": "rep-preview", "club_id": None, "status": "active", "preview": True, "rep_preview": name,
                "first_name": name.split(" ")[0], "last_name": "", "role": "Other",
                "email": self.reps.email_of(name) if self.reps else "", "terms_accepted_at": iso(), "session_version": 1}

    TEST_EMAIL = "jrco-test+{}@jrcogolf.com"   # never emailed: the link below signs it in

    def test_link(self, club_id) -> str:
        """'Test as this customer': a real sign-in on the club as a JR & Co. test person, so whatever Justin
        submits goes through for real (Inbox, emails). Unlike a preview, it saves."""
        club = self.s.get("portal_clubs", id=club_id)
        if not club or club["status"] != "approved":
            raise PortalError("Only approved clubs can be tested.", 404)
        email = self.TEST_EMAIL.format(club["id"][:8])
        m = next((r for r in self.s.find("portal_members", email=email) if r["status"] != "removed"), None)
        fields = {"club_id": club["id"], "status": "active", "first_name": "JR & Co.", "last_name": "test",
                  "role": "Other", "terms_accepted_at": iso()}
        if m:
            m = self.s.update("portal_members", m["id"], fields) or m
        else:
            m = self.s.insert("portal_members", {"email": email, "session_version": 1, "joined_via": "admin", **fields})
        return f"{self.portal_url}/#session={self.session_for(m)}"

    def _preview_member(self, data) -> dict:
        if time.time() - int(data.get("t") or 0) > self.PREVIEW_MINUTES * 60:
            raise PortalError("This preview has ended. Open it again from the Client Portal page.", 401)
        club = self.s.get("portal_clubs", id=data["preview"])
        if not club:
            raise PortalError("Please sign in again.", 401)
        return {"id": "preview", "club_id": club["id"], "status": "active", "preview": True,
                "first_name": "JR & Co.", "last_name": "preview", "role": "Head Pro", "email": "",
                "terms_accepted_at": iso(), "session_version": 1}

    # ── who am I ──
    def me(self, m) -> dict:
        rep = self.reps.rep_for(m) if self.reps else None
        if rep:   # a JR & Co. sales rep: their own pages, no club
            return {"step": "rep", "preview": bool(m.get("preview")), "member": self._public_member(m), "club": None, "rep": rep,
                    "canManage": False, "options": {"states": sorted(STATES), "products": __import__("rep_portal").REQUEST_PRODUCTS}}
        club = self.s.get("portal_clubs", id=m["club_id"]) if m.get("club_id") else None
        qr_signup = m.get("joined_via") == "qr"   # the QR form asked only name and mobile, no role
        if not m.get("first_name") or not m.get("terms_accepted_at") or (not m.get("role") and not qr_signup):
            step = "profile"
        elif not club:
            step = "club"
        elif club["status"] == "approved" and m["status"] == "active":
            step = "dashboard"
        else:
            step = "pending"
        return {
            "step": step,
            "preview": bool(m.get("preview")),
            "member": self._public_member(m),
            "club": self._public_club(club) if club and step == "dashboard" else None,
            # Only ever echo what they typed, never a matched club's real name (protects the client list).
            "pendingClubName": (m.get("claimed_club") or (club or {}).get("name")) if step == "pending" else None,
            "canManage": self._can_manage(m, club),
            "options": {"roles": ROLES, "clubTypes": CLUB_TYPES, "holes": HOLES, "products": PRODUCTS,
                        "seasons": SEASONS, "heardFrom": HEARD_FROM,
                        "payment": [{"value": k, "label": v} for k, v in PAYMENT.items()],
                        "states": sorted(STATES)},
        }

    def _can_manage(self, m, club):
        """Director, head pro or GM; or anyone, if the club has no one in those roles yet."""
        if not club or m.get("status") != "active":
            return False
        if m.get("role") in MANAGER_ROLES:
            return True
        managers = [r for r in self.s.find("portal_members", club_id=club["id"], status="active")
                    if r.get("role") in MANAGER_ROLES]
        return not managers

    @staticmethod
    def _public_member(m):
        keys = ["id", "email", "first_name", "last_name", "role", "phone", "notify_pref", "status",
                "last_login_at", "created_at", "terms_accepted_at"]
        return {k: m.get(k) for k in keys}

    def _public_club(self, c):
        keys = ["id", "name", "status", "club_type", "holes", "city", "state", "interests", "buy_seasons",
                "heard_from", "email_domain", "studio_name"]
        out = {k: c.get(k) for k in keys}
        acct = c.get("account") or {}
        out["account"] = {k: v for k, v in acct.items() if k not in ("fileBase64",)}
        out["logos"] = [self._logo_public(c, l) for l in (c.get("logos") or [])]
        out["primaryLogo"] = c.get("primary_logo") or (out["logos"][0]["id"] if out["logos"] else None)
        out["needsAccount"] = self.needs_account(c)
        out["minQty"] = self.min_qty(c)
        out["minRules"] = self.rules_for(c)
        out["flexMin"] = self.flex_min(c)
        return out

    @staticmethod
    def needs_account(club) -> bool:
        """A company we added from the Studio that has no wholesale account yet (no shipping, billing or tax form)."""
        return bool(club) and not club.get("directory_company") and not club.get("account_submitted_at")

    def _logo_public(self, club, logo):
        t = self.logo_ser.dumps({"c": club["id"], "l": logo["id"]})
        return {"id": logo["id"], "name": logo.get("name") or "Logo",
                "url": f"{self.api_url}/api/portal/logo/{club['id']}/{logo['id']}?t={t}",
                "uploadedAt": logo.get("uploaded_at")}

    # ── about you ──
    def save_profile(self, m, body) -> dict:
        first, last = clean(body.get("firstName"), 60), clean(body.get("lastName"), 60)
        role = pick(body.get("role"), ROLES)
        phone = norm_phone(body.get("phone"))
        if not first or not last:
            raise PortalError("Add your first and last name.")
        if not role:
            raise PortalError("Pick your role.")
        if not phone:
            raise PortalError("Add a 10 digit mobile number.")
        if not m.get("terms_accepted_at") and not body.get("acceptTerms"):
            raise PortalError("Please accept the terms to continue.")
        fields = {"first_name": first, "last_name": last, "role": role, "phone": phone, "notify_pref": "Email"}
        if not m.get("terms_accepted_at"):
            fields["terms_accepted_at"] = iso()
        m = self.s.update("portal_members", m["id"], fields) or {**m, **fields}
        self._detect_move(m)
        club = self.s.get("portal_clubs", id=m["club_id"]) if m.get("club_id") else None
        if club:
            self._flush_move(m, club)
        return self.me(self.s.get("portal_members", id=m["id"]) or m)

    def _detect_move(self, m):
        """Same person (email or phone) on another club's account before: a pro who moved."""
        if m.get("move_checked"):
            return
        others = []
        if m.get("phone"):
            others += [r for r in self.s.find("portal_members", phone=m["phone"])
                       if r["id"] != m["id"] and r.get("club_id") and r.get("club_id") != m.get("club_id")]
        others += [r for r in self.s.find("portal_members", email=m["email"])
                   if r["id"] != m["id"] and r.get("club_id") and r.get("club_id") != m.get("club_id")]
        fields = {"move_checked": True}
        if others:
            others.sort(key=lambda r: r.get("created_at") or "")
            from_club = self.s.get("portal_clubs", id=others[-1]["club_id"])
            if from_club:
                fields["move_from"] = from_club["name"]
                fields["move_from_club_id"] = from_club["id"]
        self.s.update("portal_members", m["id"], fields)
        m.update(fields)

    def _flush_move(self, m, to_club):
        m = self.s.get("portal_members", id=m["id"]) or m
        if not m.get("move_from") or m.get("move_alerted"):
            return
        if m.get("move_from_club_id") == to_club["id"]:
            return
        self.s.update("portal_members", m["id"], {"move_alerted": True})
        self._alert("moved", to_club, m, {"fromClub": m["move_from"], "fromClubId": m.get("move_from_club_id")})

    # ── your club (private matching) ──
    def _directory_match(self, name, city, state):
        if not self.read_directory:
            return None
        try:
            values = self.read_directory() or []
        except Exception:
            log.exception("[portal] Directory read failed")
            return None
        if len(values) < 2:
            return None
        headers = [str(h or "").strip().lower() for h in values[0]]

        def col(*names):
            for n in names:
                if n.lower() in headers:
                    return headers.index(n.lower())
            return None
        ci, cc, cs = col("Company Name"), col("City", "Shipping City"), col("State", "Shipping State")
        if ci is None:
            return None
        best = None
        for row in values[1:]:
            company = row[ci] if ci < len(row) else ""
            if not company or not names_match(company, name):
                continue
            rstate = (row[cs] if cs is not None and cs < len(row) else "").strip().upper()
            rcity = (row[cc] if cc is not None and cc < len(row) else "").strip()
            if state and rstate and rstate != state:
                continue
            best = {"company": company, "city": rcity, "state": rstate}
            if city and rcity and rcity.lower() == city.lower():
                break
        return best

    def _portal_match(self, name, state):
        for c in self.s.find("portal_clubs"):
            if c["status"] not in ("approved", "pending"):
                continue
            if names_match(c.get("name") or "", name) and (not state or not c.get("state") or c["state"] == state):
                return c
        return None

    def claim_club(self, m, body) -> dict:
        """The 'your club' step. Whatever happens, the customer sees the same 'we'll confirm you' screen."""
        if m.get("club_id"):
            raise PortalError("You're already on a club account.")
        if not m.get("first_name"):
            raise PortalError("Tell us who you are first.")
        name = clean(body.get("name"), 120)
        city = clean(body.get("city"), 60)
        state = str(body.get("state") or "").strip().upper()
        if not name:
            raise PortalError("Add your club's name.")
        if not city or state not in STATES:
            raise PortalError("Add your club's city and state.")
        has_account = bool(body.get("hasAccount"))
        account = None if has_account else self._clean_account(body.get("account") or {}, m, name)
        logos = self._decode_logos(body.get("logos") or [])
        extras = {
            "club_type": pick(body.get("clubType"), CLUB_TYPES), "holes": pick(body.get("holes"), HOLES),
            "interests": pick(body.get("interests"), PRODUCTS, True),
            "buy_seasons": pick(body.get("buySeasons"), SEASONS, True),
            "heard_from": pick(body.get("heardFrom"), HEARD_FROM),
        }
        claim = {"name": name, "city": city, "state": state, "hasAccount": has_account}
        self.s.update("portal_members", m["id"], {"claimed_club": name})
        m = {**m, "claimed_club": name}

        existing = self._portal_match(name, state)
        if existing and existing["status"] == "approved":
            auto = existing.get("email_domain") and email_domain(m["email"]) == existing["email_domain"]
            m = self.s.update("portal_members", m["id"], {
                "club_id": existing["id"], "status": "active" if auto else "pending",
                "joined_via": "domain" if auto else "claim"}) or m
            self._save_logos(existing, logos, m)
            self._alert("new_member" if auto else "join_request", existing, m,
                        {"how": "club email address" if auto else "said they work here", "claim": claim})
            self._flush_move(m, existing)
            return self.me(m)
        if existing:  # another person from the same new club is already waiting
            m = self.s.update("portal_members", m["id"], {"club_id": existing["id"], "status": "pending",
                                                          "joined_via": "claim"}) or m
            self._save_logos(existing, logos, m)
            self._alert("join_request", existing, m, {"how": "said they work here", "claim": claim})
            return self.me(m)

        domain = email_domain(m["email"])
        directory = self._directory_match(name, city, state)
        club = self.s.insert("portal_clubs", {
            "name": name, "name_key": club_key(name), "status": "pending", "city": city, "state": state,
            "email_domain": domain if is_club_domain(domain) else None,
            **extras, "logos": [], "account": account or {},
            "account_submitted_at": iso() if account else None, "created_by": m["id"],
            # Which Directory row this club is: the match we found, or the name its account was filed under.
            "directory_company": (directory or {}).get("company") or (name if account else None),
        })
        self._save_logos(club, logos, m)
        m = self.s.update("portal_members", m["id"], {"club_id": club["id"], "status": "active",
                                                      "joined_via": "founder"}) or m
        if account:
            self._send_account(account)
        self._alert("new_club", club, m, {"claim": claim, "directoryMatch": directory,
                                          "accountSubmitted": bool(account)})
        self._flush_move(m, club)
        return self.me(m)

    def _clean_account(self, a, m, club_name) -> dict:
        req = lambda k, label, n=120: clean(a.get(k), n) or (_ for _ in ()).throw(PortalError(f"Add the {label}."))
        out = {
            "company": club_name,
            "firstName": clean(a.get("firstName"), 60) or m.get("first_name") or "",
            "lastName": clean(a.get("lastName"), 60) or m.get("last_name") or "",
            "shipAddr1": req("shipAddr1", "shipping address"),
            "shipAddr2": clean(a.get("shipAddr2"), 120), "shipAddr3": clean(a.get("shipAddr3"), 120),
            "city": req("city", "shipping city", 60),
            "state": str(a.get("state") or "").strip().upper(),
            "zip": req("zip", "shipping ZIP", 10),
            "shipEmail": norm_email(a.get("shipEmail")),
            "shipPhone": norm_phone(a.get("shipPhone")),
            "billingSame": "no" if str(a.get("billingSame")).lower() == "no" else "yes",
            "billPhone": norm_phone(a.get("billPhone")),
            "billEmail1": norm_email(a.get("billEmail1")),
            "billEmail2": norm_email(a.get("billEmail2")), "billEmail3": norm_email(a.get("billEmail3")),
            "paymentPreference": a.get("paymentPreference") if a.get("paymentPreference") in PAYMENT else "",
        }
        if out["state"] not in STATES:
            raise PortalError("Pick the shipping state.")
        if not out["shipEmail"]:
            raise PortalError("Add a shipping email.")
        if not out["shipPhone"]:
            raise PortalError("Add a 10 digit shipping phone.")
        if not out["billPhone"]:
            raise PortalError("Add a 10 digit billing phone.")
        if not out["billEmail1"]:
            raise PortalError("Add a billing email.")
        if not out["paymentPreference"]:
            raise PortalError("Choose how you'd like to pay.")
        if out["billingSame"] == "no":
            for k, label in (("billFirst", "billing first name"), ("billLast", "billing last name"),
                             ("billAddr1", "billing address"), ("billCity", "billing city"), ("billZip", "billing ZIP")):
                out[k] = req(k, label)
            out["billAddr2"], out["billAddr3"] = clean(a.get("billAddr2"), 120), clean(a.get("billAddr3"), 120)
            out["billState"] = str(a.get("billState") or "").strip().upper()
            if out["billState"] not in STATES:
                raise PortalError("Pick the billing state.")
        tax = a.get("taxFile") or {}
        if tax.get("data"):
            data = decode_b64(tax["data"], MAX_TAX_FILE_BYTES)
            out["fileBase64"] = base64.b64encode(data).decode()
            out["fileName"] = clean(tax.get("name"), 120) or "tax-exempt"
            out["fileMime"] = clean(tax.get("type"), 60) or "application/pdf"
        elif a.get("notTaxExempt"):
            out["notTaxExemptConfirmed"] = "yes"
        else:
            raise PortalError("Upload your tax exempt form, or confirm you're not tax exempt.")
        return out

    def _send_account(self, account):
        payload = {k: v for k, v in account.items()}

        def go():
            try:
                self.submit_account(payload)
            except Exception:
                log.exception("[portal] wholesale account form post failed for %s", account.get("company"))
        threading.Thread(target=go, daemon=True).start() if self.submit_account is post_wholesale_form else go()

    # ── logos ──
    def _decode_logos(self, items):
        out = []
        for it in (items or [])[:MAX_LOGOS]:
            mime = str((it or {}).get("type") or "").lower()
            name = clean((it or {}).get("name"), 80) or "Logo"
            ai = mime in ("application/illustrator", "application/postscript") or name.lower().endswith(".ai")
            if mime not in LOGO_TYPES and not ai:
                raise PortalError("Logos can be PNG, JPG, SVG, WEBP, PDF or Illustrator.")
            data = decode_b64(it.get("data"), MAX_LOGO_BYTES)
            if ai:   # kept as the PDF inside it, so it opens anywhere
                from vector_logo import pdf_part
                try:
                    data = pdf_part(data)
                except ValueError as e:
                    raise PortalError(str(e))
                if data is None:
                    raise PortalError("That Illustrator file couldn't be read. Save it as a PDF and try again.")
                mime = "application/pdf"
            out.append({"name": name, "mime": mime, "data": data})
        return out

    def _save_logos(self, club, logos, m):
        if not logos:
            return club
        current = list(club.get("logos") or [])
        for lg in logos:
            if len(current) >= MAX_LOGOS:
                break
            lid = uuid.uuid4().hex[:12]
            path = f"{club['id']}/{lid}.{LOGO_TYPES[lg['mime']]}"
            self.s.put_file(path, lg["data"], lg["mime"])
            current.append({"id": lid, "name": lg["name"], "path": path, "mime": lg["mime"],
                            "uploaded_at": iso(), "by": m["id"]})
        fields = {"logos": current}
        if not club.get("primary_logo") and current:
            fields["primary_logo"] = current[0]["id"]
        return self.s.update("portal_clubs", club["id"], fields) or {**club, **fields}

    def add_logo(self, m, body) -> dict:
        club = self._my_club(m)
        self._save_logos(club, self._decode_logos([body]), m)
        return self.me(m)

    def set_primary_logo(self, m, logo_id) -> dict:
        club = self._my_club(m)
        if not any(l["id"] == logo_id for l in club.get("logos") or []):
            raise PortalError("We couldn't find that logo.", 404)
        self.s.update("portal_clubs", club["id"], {"primary_logo": logo_id})
        return self.me(m)

    def logo_file(self, club_id, logo_id, token):
        try:
            data = self.logo_ser.loads(token or "", max_age=LOGO_LINK_HOURS * 3600)
        except (BadSignature, SignatureExpired):
            raise PortalError("Link expired.", 403)
        if data.get("c") != club_id or data.get("l") != logo_id:
            raise PortalError("Not found.", 404)
        club = self.s.get("portal_clubs", id=club_id)
        logo = next((l for l in (club or {}).get("logos") or [] if l["id"] == logo_id), None)
        if not logo:
            raise PortalError("Not found.", 404)
        content, _ = self.s.get_file(logo["path"])
        if content is None:
            raise PortalError("Not found.", 404)
        return content, logo["mime"]

    def update_club(self, m, body) -> dict:
        club = self._my_club(m)
        fields = {}
        for k, col, allowed in (("interests", "interests", PRODUCTS), ("buySeasons", "buy_seasons", SEASONS)):
            if k in body:
                fields[col] = pick(body.get(k), allowed, True)
        if "account" in body:
            acct = dict(club.get("account") or {})
            a = body.get("account") or {}
            for k in ("shipAddr1", "shipAddr2", "shipAddr3", "city", "zip"):
                if k in a:
                    acct[k] = clean(a.get(k), 120)
            if "state" in a and str(a["state"]).upper() in STATES:
                acct["state"] = str(a["state"]).upper()
            for k in ("shipEmail", "billEmail1", "billEmail2", "billEmail3"):
                if k in a:
                    acct[k] = norm_email(a.get(k))
            for k in ("shipPhone", "billPhone"):
                if k in a:
                    acct[k] = norm_phone(a.get(k)) or acct.get(k, "")
            fields["account"] = acct
            synced = self._sync_account(club, a, acct)
            self._alert("club_updated", club, m, {"changes": sorted(a.keys()), "synced": synced})
        if fields:
            self.s.update("portal_clubs", club["id"], fields)
        return self.me(m)

    # Portal account fields -> the Edit Customer / Directory field names.
    SYNC_KEYS = {"shipAddr1": "streetAddress1", "shipAddr2": "streetAddress2", "shipAddr3": "streetAddress3",
                 "city": "city", "state": "state", "zip": "zipCode", "shipEmail": "shippingEmail",
                 "shipPhone": "shippingPhone", "billPhone": "billingPhone", "billEmail1": "billingEmail1",
                 "billEmail2": "billingEmail2", "billEmail3": "billingEmail3"}

    def _sync_account(self, club, changed, acct):
        """Push a customer's own edits to the Directory sheet, Supabase and QuickBooks."""
        company = club.get("directory_company")
        if not self.sync_customer or not company:
            return "not linked"
        changes = {self.SYNC_KEYS[k]: acct.get(k, "") for k in changed if k in self.SYNC_KEYS}
        if not changes:
            return "nothing to sync"
        try:
            ok, result = self.sync_customer(company, changes)
        except Exception:
            log.exception("[portal] customer sync failed for %s", company)
            return "failed"
        if not ok:
            log.warning("[portal] customer sync for %s: %s", company, result)
            return "failed"
        qbo = (result or {}).get("quickbooks") or {}
        return "Directory, Supabase and QuickBooks" if qbo.get("updated") else "Directory and Supabase"

    def _my_club(self, m):
        club = self.s.get("portal_clubs", id=m.get("club_id")) if m.get("club_id") else None
        if not club or club["status"] != "approved" or m["status"] != "active":
            raise PortalError("Your club account isn't active yet.", 403)
        return club

    # ── designs from the Headcover Studio ──
    def _studio_names(self, club):
        out = [n for n in (club.get("studio_name"), club.get("name"), club.get("directory_company")) if n]
        # "Hedberg Golf LLC (Country Club of Farmington)": the club in the brackets and the company before them are
        # its names too, so a Studio session saved as "Country Club of Farmington" lands in this account
        for n in list(out):
            m = re.match(r"^\s*(.+?)\s*\((.+)\)\s*$", n)
            if m:
                out += [x for x in (m.group(2), m.group(1)) if len(x) >= 6 and x not in out]
        return out

    def _club_sessions(self, club):
        if not self.studio:
            return []
        names = tuple(self._studio_names(club))
        return [r for r in self.studio.sessions() if self._is_club(names, r["club"])]

    def approval_kit(self, alert_id) -> dict:
        """Everything the order form needs to enter an approved design (Start orders on the approval): the company,
        the design number, one line per product to order (each order is one product), the needed-by date and notes.
        Nothing is entered on its own: Justin reviews and submits each order."""
        a = self.s.get("portal_alerts", id=alert_id)
        if not a or a.get("kind") != "design_approved":
            raise PortalError("That approval isn't in the inbox anymore.", 404)
        club = self.s.get("portal_clubs", id=a.get("club_id")) or {}
        p = a.get("payload") or {}
        number = str(p.get("designNo") or "")
        d = next((x for x in self._club_sessions(club) if x["number"] == number), None) if club else None
        items = [x for x in p.get("items") or [] if isinstance(x, dict)]
        lines = [x for x in items if x.get("reaction") == "love" and (x.get("qty") or 0) > 0]
        m = self.s.get("portal_members", id=a.get("member_id")) if a.get("member_id") else None
        pics = {}   # the 3D picture the customer approved, per design and product: the record of what it looks like
        try:
            for pg in (self._design_pages(club, d) if d else []):
                for x in pg.get("products") or []:
                    pics[(pg["letter"], x["product"])] = x.get("url")
        except Exception:
            log.exception("[portal] approval pictures")
        return {
            "alertId": a["id"], "status": a.get("status"), "designNo": number,
            "club": club.get("name") or "", "studioClub": (d or {}).get("club") or club.get("studio_name") or club.get("name") or "",
            "company": club.get("directory_company") or club.get("name") or "",
            "lines": [{"letter": x.get("letter") or "", "design": x.get("design") or "", "product": x.get("product") or "",
                       "qty": x.get("qty") or 0, "note": x.get("note") or "",
                       "picUrl": pics.get((x.get("letter") or "", x.get("product") or ""))} for x in lines],
            # products they want changed first: listed, not ordered
            "notOrdered": [{"letter": x.get("letter") or "", "design": x.get("design") or "", "product": x.get("product") or "",
                            "reaction": x.get("reaction"), "note": x.get("note") or ""}
                           for x in items if x not in lines and x.get("reaction") != "drop"],
            "neededBy": p.get("neededBy"), "reason": p.get("reason") or "", "note": p.get("note") or "",
            "approvedBy": f"{(m or {}).get('first_name') or ''} {(m or {}).get('last_name') or ''}".strip() or (m or {}).get("email") or "",
            "createdAt": a.get("created_at"),
        }

    def _file_link(self, club, number, kind):
        ser = self.file_ser if kind == "proof" else self.pic_ser   # the PDF link expires; pictures stay put
        t = ser.dumps({"c": club["id"], "n": number, "k": kind})
        return f"{self.api_url}/api/portal/design-file/{club['id']}/{number}/{kind}?t={t}"

    def designs(self, m) -> list:
        """The club's designs that JR & Co. sent them (newest first), each with its latest review."""
        club = self._my_club(m)
        reviews = self.s.find("portal_design_reviews", club_id=club["id"])
        people = {r["id"]: r for r in self.s.find("portal_members", club_id=club["id"])}
        out = []
        for d in self._club_sessions(club):
            mine = sorted([r for r in reviews if r["design_no"] == d["number"]], key=lambda r: r.get("created_at") or "")
            current = [r for r in mine if r.get("version") == d["updated"]]
            last = current[-1] if current else None
            # their answers on the version before this one: kept, so after Justin's changes they only look at those
            before = mine[-1] if mine and not current else None
            by = people.get((last or {}).get("member_id")) or {}
            pages = self._design_pages(club, d)
            out.append({
                # the count they see is the designs they can actually review, not every design in Justin's session
                "number": d["number"], "updated": d["updated"], "count": len(pages) if pages else d["count"],
                "pages": pages,
                "details": (last or {}).get("details") or None,
                "previous": {**((before or {}).get("details") or {}), "note": (before or {}).get("note") or "",
                             "status": (before or {}).get("status")} if before else None,
                "ordered": bool(d.get("orders")),
                "thumbUrl": self._thumb_url(club, d),
                "proofUrl": self._file_link(club, d["number"], "proof"),
                "status": (last or {}).get("status") or ("ordered" if d.get("orders") else "updated" if mine else "waiting"),
                "note": (last or {}).get("note") or "",
                "reviewedBy": f"{by.get('first_name') or ''} {by.get('last_name') or ''}".strip() or None,
                "reviewedAt": (last or {}).get("created_at"),
                "earlierRequests": [{"note": r.get("note"), "at": r.get("created_at")} for r in mine
                                    if r.get("status") == "changes" and r is not last][-5:],
                "threads": self._threads(club, d["number"], mine, people),
            })
        return out

    # ── the conversation on a design: the club's change notes and JR & Co.'s replies, per design letter ──
    # Built from every change request the club ever sent (so older requests show too) plus the replies either side
    # sent since (portal_alerts kind design_reply). Key "" is the note on the whole design session.
    def _threads(self, club, number, reviews=None, people=None) -> dict:
        if reviews is None:
            reviews = [r for r in self.s.find("portal_design_reviews", club_id=club["id"]) if r.get("design_no") == number]
        if people is None:
            people = {r["id"]: r for r in self.s.find("portal_members", club_id=club["id"])}
        name = lambda mid: (lambda m: f"{m.get('first_name') or ''} {m.get('last_name') or ''}".strip() or club.get("name") or "")(people.get(mid) or {})
        out = {}
        add = lambda letter, msg: out.setdefault(letter or "", []).append(msg)
        for r in reviews:
            if r.get("status") != "changes":
                continue
            who, at = name(r.get("member_id")), r.get("created_at")
            seen = set()
            for x in ((r.get("details") or {}).get("items") or []):
                n = (x.get("note") or "").strip()
                L = x.get("letter") or ""
                # "Please draw it on a Fairway" is how the portal asks for another product: not something they wrote
                if not n or (L, n) in seen or (x.get("asked") and n.startswith("Please draw it on a")):
                    continue
                seen.add((L, n))
                add(L, {"from": "club", "who": who, "text": n, "at": at})
            if (r.get("note") or "").strip():
                add("", {"from": "club", "who": who, "text": r["note"].strip(), "at": at})
        for a in self.s.find("portal_alerts", club_id=club["id"]):
            p = a.get("payload") or {}
            if a.get("kind") != "design_reply" or str(p.get("designNo") or "") != str(number):
                continue
            jr = p.get("from") == "jr"
            add(p.get("letter") or "", {"from": "jr" if jr else "club", "who": "JR & Co." if jr else name(a.get("member_id")),
                                        "text": p.get("text") or "", "at": a.get("created_at")})
        for v in out.values():
            v.sort(key=lambda x: x.get("at") or "")
        return out

    def reply_design(self, m, number, letter, text) -> dict:
        """The club answers on a design's conversation (no new review needed). Justin gets it in his inbox."""
        club = self._my_club(m)
        text = clean(text, 2000).strip()
        if not text:
            raise PortalError("Write a reply first.")
        d = next((x for x in self._club_sessions(club) if x["number"] == number), None)
        if not d:
            raise PortalError("We couldn't find that design.", 404)
        names = {pg["letter"]: pg["name"] for pg in self._design_pages(club, d)}
        letter = clean(letter or "", 4)
        self._alert("design_reply", club, m, {"designNo": number, "letter": letter, "design": names.get(letter, ""),
                                              "text": text, "from": "club"})
        return {"threads": self._threads(club, number)}

    def admin_reply_design(self, club_id, number, letter, text) -> dict:
        """Justin's reply on a design's conversation, from the Studio. Shows under that design in the club's portal."""
        club = self.s.get("portal_clubs", id=club_id)
        if not club:
            raise PortalError("Club not found.", 404)
        text = clean(text, 2000).strip()
        if not text:
            raise PortalError("Write a reply first.")
        self.s.insert("portal_alerts", {"kind": "design_reply", "club_id": club["id"], "member_id": None, "status": "done",
                                        "payload": {"designNo": clean(number, 20), "letter": clean(letter or "", 4),
                                                    "text": text, "from": "jr"}})
        return {"threads": self._threads(club, clean(number, 20))}

    def admin_design_thread(self, club_id, number) -> dict:
        club = self.s.get("portal_clubs", id=club_id)
        if not club:
            raise PortalError("Club not found.", 404)
        return {"threads": self._threads(club, clean(number, 20))}

    # ── the Studio's QR code: opens the new design here; signing in from it joins that company ──
    QR_DAYS = 14
    SHARE_PAGE = os.environ.get("STUDIO_SHARE_PAGE", "https://headcoverstudio.jrcogolf.com/designs")

    def _qr_find(self, token):
        """(studio session, its portal company) for the QR code's token. Either can be None while it's still sending."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", token or ""):
            raise PortalError("That link isn't right. Ask JR & Co. for a new one.", 404)
        row = next((r for r in (self.studio.sessions() if self.studio else []) if r.get("share") == token), None)
        if not row:
            return None, None
        club = next((c for c in self.s.find("portal_clubs")
                     if c["status"] == "approved" and self._is_club(tuple(self._studio_names(c)), row["club"])), None)
        return row, club

    def _qr_expired(self, row):
        at = parse_iso(row.get("updated"))
        return bool(at and at + _dt.timedelta(days=self.QR_DAYS) < now())

    def qr_view(self, token) -> dict:
        """What the scan shows before anyone signs in: the company, the designs' pictures and the PDF."""
        row, club = self._qr_find(token)
        pdf = f"{self.SHARE_PAGE}/{token}"
        if not row:
            return {"ready": False, "pdf": pdf}
        if not club or self._qr_expired(row):
            return {"ready": True, "pdfOnly": True, "expired": self._qr_expired(row), "pdf": pdf}
        pages = []
        for pg in self._design_pages(club, row):
            base = next((x for x in pg["products"] if x["base"]), pg["products"][0] if pg["products"] else None)
            if base:
                pages.append({"letter": pg["letter"], "name": pg["name"], "product": base["product"], "url": base["url"]})
        return {"ready": True, "club": club["name"], "number": row["number"], "count": row["count"], "pages": pages, "pdf": pdf}

    def qr_start(self, token, body) -> dict:
        """The QR page's email box. Someone we know gets a code straight away; someone new first gives their
        name and mobile, then gets the code (it proves the email is theirs)."""
        row, club = self._qr_find(token)
        if not row or not club:
            raise PortalError("That design isn't ready yet. Try again in a minute.", 404)
        if self._qr_expired(row):
            raise PortalError("This QR code has expired. Sign in with your email, or ask JR & Co. for a new one.", 410)
        email = norm_email(body.get("email"))
        if not email:
            raise PortalError("Enter a valid email address.")
        m = self._active_or_latest(email)
        known = bool(m and m["status"] != "removed" and m.get("first_name"))
        if not known:
            first, last = clean(body.get("firstName"), 60), clean(body.get("lastName"), 60)
            phone = norm_phone(body.get("phone"))
            if not (first or last or body.get("phone")):
                return {"needInfo": True}
            if not first or not last:
                raise PortalError("Add your first and last name.")
            if not phone:
                raise PortalError("Add a 10 digit mobile number.")
            fields = {"first_name": first, "last_name": last, "phone": phone, "notify_pref": "Email",
                      "terms_accepted_at": iso(), "joined_via": "qr"}
            if m and m["status"] != "removed":
                self.s.update("portal_members", m["id"], fields)
            else:
                self.s.insert("portal_members", {"email": email, "status": "new", "session_version": 1, **fields})
        self.start_signin(email)
        return {"sent": True}

    def _domain_fits(self, club, email) -> bool:
        """Their email is the club's own address: the club's domain, or the work domain someone already on the
        club uses (never gmail and the like, never ours)."""
        d = email_domain(email)
        if not is_club_domain(d) or d == "jrcogolf.com":
            return False
        if club.get("email_domain") == d:
            return True
        return any(email_domain(r.get("email")) == d and not self._is_jr(r)
                   for r in self.s.find("portal_members", club_id=club["id"], status="active"))

    def qr_join(self, m, token) -> dict:
        """Signed in from the QR code: they're on that company's account (JR & Co. handed them the code)."""
        if m.get("preview"):
            raise PortalError("This is a preview, so nothing here is saved.", 403)
        row, club = self._qr_find(token)
        if not row or not club:
            raise PortalError("That design isn't ready yet. Try again in a minute.", 404)
        if self._qr_expired(row):
            raise PortalError("This QR code has expired. Sign in with your email, or ask JR & Co. for a new one.", 410)
        fits = self._domain_fits(club, m.get("email"))
        how = f"scanned the QR code for design {row['number']}"
        if m.get("club_id") == club["id"]:
            # Justin invited them, or their email is the club's: in. Waiting on approval: still waiting.
            if m["status"] == "invited" or (m["status"] == "pending" and fits):
                m = self.s.update("portal_members", m["id"], {"status": "active"}) or {**m, "status": "active"}
        elif m.get("club_id") and m["status"] in ("active", "pending", "invited"):
            raise PortalError("You're signed in to another company's portal. Sign out, then scan the code again.", 409)
        else:
            status = "active" if fits else "pending"
            m = self.s.update("portal_members", m["id"], {"club_id": club["id"], "status": status, "joined_via": "qr"}) \
                or {**m, "club_id": club["id"], "status": status, "joined_via": "qr"}
            if fits:
                self._alert("new_member", club, m, {"how": how + " (club email address)"})
            else:
                self._alert("join_request", club, m, {"how": how})
            self._detect_move(m)
        return {"me": self.me(m), "number": row["number"]}

    def design_opened(self, m, number) -> None:
        """Log each time someone at the club opens a design (Justin's previews and JR & Co. test sign-ins don't count)."""
        if m.get("preview") or self._is_jr(m):
            return
        club = self._my_club(m)
        d = next((x for x in self._club_sessions(club) if x["number"] == str(number)), None)
        if not d:
            raise PortalError("That design isn't here anymore.", 404)
        self.s.insert("portal_design_views", {"club_id": club["id"], "member_id": m["id"],
                                              "design_no": d["number"], "version": d["updated"]})

    @staticmethod
    def _is_jr(m) -> bool:
        """A JR & Co. person ('Test as this customer', or anyone with a jrcogolf.com address), not the customer."""
        e = str((m or {}).get("email") or "").lower()
        return e.startswith("jrco-test+") or e.endswith("@jrcogolf.com")

    def _customer_views(self, views, people) -> list:
        """Opens by the customer only: JR & Co.'s own test opens are left out (Justin, Dec 4)."""
        return [v for v in views if not self._is_jr(people.get(v.get("member_id")))]

    def admin_club_designs(self, club_id) -> dict:
        """Every design sent to the club, with how many times they opened it and who opened it last."""
        club = self.s.get("portal_clubs", id=club_id)
        if not club:
            raise PortalError("Club not found.", 404)
        people = {r["id"]: r for r in self.s.find("portal_members", club_id=club["id"])}
        views = self._customer_views(self.s.find("portal_design_views", club_id=club["id"]), people)
        out = []
        for d in self._club_sessions(club):
            mine = sorted([v for v in views if v["design_no"] == d["number"]], key=lambda v: v.get("created_at") or "")
            last = mine[-1] if mine else None
            by = people.get((last or {}).get("member_id")) or {}
            who = sorted({f"{(people.get(v['member_id']) or {}).get('first_name') or ''} "
                          f"{(people.get(v['member_id']) or {}).get('last_name') or ''}".strip() for v in mine} - {""})
            out.append({
                "number": d["number"], "updated": d["updated"], "count": d["count"],
                "thumbUrl": self._thumb_url(club, d),
                "opens": len(mine),
                "opensThisVersion": len([v for v in mine if v.get("version") == d["updated"]]),
                "lastOpened": (last or {}).get("created_at"),
                "lastBy": f"{by.get('first_name') or ''} {by.get('last_name') or ''}".strip() or None,
                "people": who,
            })
        return {"designs": out}

    STALE_DAYS = 365

    ENGINE_VER_URL = os.environ.get("STUDIO_ENGINE_VER_URL", "https://machineschedule.netlify.app/engine-ver.json")

    def current_pic_ver(self) -> str:
        """The version a portal picture must be drawn with to be current: the Studio's data (this server) and its
        drawing code (the live Studio build, read from its engine-ver.json; a minute's cache). '' if unknown."""
        try:
            from studio_data import data_version
            data = data_version()
        except Exception:
            return ""
        c = getattr(self, "_eng", None)
        if not c or time.time() - c[1] > 60:
            eng = ""
            try:
                with urllib.request.urlopen(urllib.request.Request(self.ENGINE_VER_URL, headers={"Cache-Control": "no-cache"}), timeout=4) as r:
                    import json as _json
                    eng = str(_json.loads(r.read().decode() or "{}").get("ver") or "")
            except Exception:
                log.warning("[portal] couldn't read the Studio's engine version")
            if not eng and c:
                eng = c[0]
            self._eng = c = (eng, time.time())
        if c[0]:
            return f"{data}.{c[0]}"
        seen = getattr(self, "_seen_ver", "")   # what the Studio last reported, if the build file can't be read
        return seen if seen.split(".")[0] == data else ""

    def _pic_stale(self, d, pic, cur) -> bool:
        """Off (Justin, Dec 3): an older picture keeps showing until the design is saved again, rather than an
        'Updating' card, since the Studio no longer redraws every sent design on its own."""
        return False

    def updating_url(self):
        return f"{self.api_url}/api/portal/updating.jpg"

    def stale_pictures(self, ver) -> list:
        """Sent designs (not ordered yet) whose portal pictures were drawn by an older Studio than `ver`: the Studio
        redraws them in the background, so a change to the patterns shows on everyone's link."""
        if not self.studio or not ver:
            return []
        self._seen_ver = ver
        cutoff = now() - _dt.timedelta(days=self.STALE_DAYS)
        out = []
        for d in self.studio.sessions():
            at = parse_iso(d.get("updated"))
            if d.get("orders") or (at and at < cutoff) or d.get("picVer") == ver:
                continue
            out.append({"number": d["number"], "club": d.get("club", ""), "updated": d.get("updated")})
        return out

    REMIND_DAYS = 5

    def _reminder_due(self, club, d, status, opened, reminders) -> dict:
        """A nudge for a design they haven't answered: 'unopened' when nobody has opened it 5 days after it was sent,
        'quiet' when it was opened but not in the last 5 days. Never once they've answered (approved, changes)."""
        if not club or status not in ("waiting", "updated"):
            return {"remind": None, "remindAny": None, "lastReminded": None}
        mine = sorted([r for r in reminders if r.get("club_id") == club["id"] and (r.get("payload") or {}).get("designNo") == d["number"]],
                      key=lambda r: r.get("created_at") or "")
        last_rem = mine[-1].get("created_at") if mine else None
        week = now() - _dt.timedelta(days=self.REMIND_DAYS)
        since = lambda t: parse_iso(t) if t else None
        sent, last_open = since(d.get("updated")), since(opened[-1].get("created_at")) if opened else None
        kind = None
        if not opened and sent and sent <= week:
            kind = "unopened"
        elif opened and last_open and last_open <= week:
            kind = "quiet"
        if kind and last_rem and (since(last_rem) or now()) > week:
            kind = None   # reminded in the last 5 days: wait before another
        # Justin can send one any time it's waiting on them (the flag above is just for 5 days with no answer)
        return {"remind": kind, "remindAny": "quiet" if opened else "unopened", "lastReminded": last_rem}

    def reminder_draft(self, club_id, design_no, kind) -> dict:
        """The two reminder emails, ready for Justin to edit before they go. {first} becomes each person's first name."""
        club = self.s.get("portal_clubs", id=club_id)
        if not club:
            raise PortalError("Club not found.", 404)
        name = club.get("name") or "your club"
        people = [r for r in self._club_people(club) if not self._is_jr(r)]
        seen = lambda r: (r.get("last_seen_at") or r.get("last_login_at") or "", r.get("created_at") or "")
        pick = {max(people, key=seen)["id"]} if people else set()
        if kind == "quiet":
            subject = f"Any favorites in your {name} designs?"
            body = (f"Hi {{first}},\n\nThanks for taking a look at the headcover designs we put together for {name}. "
                    "Have you had a chance to pick your favorites?\n\n"
                    "In your portal you can mark each design as love it or change it. If something isn't quite right, "
                    "a quick note on that design is all we need, and we'll send back a new version. When you're ready, "
                    "pick your quantities and approve it right there.\n\n"
                    "If you have a date you need them by, let me know and we'll plan around it.")
        else:
            subject = f"Your {name} headcover designs are ready to see"
            body = (f"Hi {{first}},\n\nI wanted to make sure you saw the new headcover designs we put together for {name}. "
                    "They're waiting in your JR & Co. Client Portal, where you can see each one in 3D on every product.\n\n"
                    "To get in, go to jrclientportal.com and enter this email address. We'll send you a sign in code "
                    "from info@jrcogolf.com, so there's no password to remember.\n\n"
                    "Happy to walk through them on a quick call if that's easier.")
        return {"club": {"id": club["id"], "name": name}, "kind": "quiet" if kind == "quiet" else "unopened",
                "subject": subject, "body": body, "signature": email_signature()["text"], "from": portal_sender(),
                "people": [{"id": r["id"], "email": r["email"], "checked": r["id"] in pick,
                            "name": f"{r.get('first_name') or ''} {r.get('last_name') or ''}".strip(),
                            "signedIn": bool(r.get("last_login_at"))} for r in people]}

    def send_reminder(self, club_id, design_no, kind, member_ids, subject, body, sample=False) -> dict:
        """Send the reminder (as Justin edited it) to each ticked person, from the portal, signed to match the sender.
        sample: only to Justin, nothing logged."""
        club = self.s.get("portal_clubs", id=club_id)
        if not club:
            raise PortalError("Club not found.", 404)
        subject, body = clean(subject, 200), str(body or "").strip()[:5000]
        if not subject or not body:
            raise PortalError("Write a subject and a message first.")
        people = [r for r in self._club_people(club) if r["id"] in set(member_ids or []) and not self._is_jr(r)]
        if not people and not sample:
            raise PortalError("Tick at least one person to email.")
        def one(to, first):
            text = body.replace("{first}", first or "there")
            inner = "".join(para(html.escape(x).replace("\n", "<br>")) for x in text.split("\n\n") if x.strip())
            inner += button(self.portal_url, "See your designs")
            self.signed_mail(to, subject, "Your designs", inner, f"{text}\n\nSee your designs: {self.portal_url}")
        if sample:
            one(self.admin_email, (people[0].get("first_name") if people else "") or "Justin")
            return {"sent": [self.admin_email]}
        for r in people:
            one(r["email"], (r.get("first_name") or "").strip())
        design_no = clean(design_no, 20)
        self.s.insert("portal_alerts", {"kind": "design_reminder", "club_id": club["id"], "member_id": None, "status": "done",
                                        "payload": {"designNo": design_no, "kind": kind, "to": [r["email"] for r in people]}})
        return {"sent": [r["email"] for r in people]}

    def admin_open_designs(self) -> dict:
        """Every design sent from the Studio that hasn't been ordered yet, newest first: which club it's
        matched to in the portal (or none yet), where it stands, and how often they've opened it."""
        if not self.studio:
            return {"designs": []}
        clubs = [c for c in self.s.find("portal_clubs") if c.get("status") == "approved"]
        names = [(c, tuple(self._studio_names(c))) for c in clubs]
        people = {m["id"]: m for m in self.s.find("portal_members")}
        reviews, views = self.s.find("portal_design_reviews"), self._customer_views(self.s.find("portal_design_views"), people)
        alerts = self.s.find("portal_alerts")
        reminders = [r for r in alerts if r.get("kind") == "design_reminder"]
        hidden = self._hidden_designs(alerts)
        out = []
        for d in self.studio.sessions():
            if d.get("orders") or d["number"] in hidden:
                continue
            club = next((c for c, n in names if self._is_club(n, d["club"])), None)
            if not club:   # sent before companies were added on their own
                club = self.studio_company_sent(d["club"])
                if club:
                    names.append((club, tuple(self._studio_names(club))))
            cid = club["id"] if club else None
            mine = sorted([r for r in reviews if r["design_no"] == d["number"] and r.get("club_id") == cid],
                          key=lambda r: r.get("created_at") or "") if club else []
            last = next((r for r in reversed(mine) if r.get("version") == d["updated"]), None)
            opened = sorted([v for v in views if v["design_no"] == d["number"] and v.get("club_id") == cid],
                            key=lambda v: v.get("created_at") or "") if club else []
            by = people.get((opened[-1] if opened else {}).get("member_id")) or {}
            status = (last or {}).get("status") or ("updated" if mine else "waiting")
            if status == "approved" and ((last or {}).get("details") or {}).get("waitingOnAccount"):
                status = "account"
            out.append({
                "number": d["number"], "company": d["club"], "count": d["count"], "sent": d["updated"],
                "club": {"id": club["id"], "name": club["name"],
                         "people": len([x for x in people.values() if x.get("club_id") == club["id"] and x["status"] != "removed"]),
                         "needsAccount": self.needs_account(club)} if club else None,
                "status": "approved" if status == "approved" else status,
                "note": (last or {}).get("note") or "",
                "opens": len(opened),
                "lastOpened": opened[-1].get("created_at") if opened else None,
                # opened since Justin last saved it (the version they're looking at now)
                "opensSinceSaved": len([v for v in opened if v.get("version") == d["updated"]]),
                **self._reminder_due(club, d, status, opened, reminders),
                "lastBy": f"{by.get('first_name') or ''} {by.get('last_name') or ''}".strip() or None,
                "log": self._design_log(d, cid, mine, opened, alerts, people) if club else [],
                "thumbUrl": (self._pic_url(d["thumbId"], f"{self.api_url}/api/portal/admin-thumb/{d['thumbId']}"
                                           f"?t={self.pic_ser.dumps({'a': d['thumbId']})}") if d.get("thumbId") else None),
            })
        return {"designs": out}

    def _hidden_designs(self, alerts=None) -> set:
        """Design numbers Justin took off the Designs tab (tests and the like). Nothing else changes: the session, the
        club's portal and orders stay as they are."""
        return {str((a.get("payload") or {}).get("designNo")) for a in (alerts if alerts is not None else self.s.find("portal_alerts"))
                if a.get("kind") == "design_hidden" and a.get("status") == "done"}

    def hide_design(self, number, hide=True) -> dict:
        number = clean(number, 20)
        rows = [a for a in self.s.find("portal_alerts") if a.get("kind") == "design_hidden" and str((a.get("payload") or {}).get("designNo")) == number]
        if hide and not any(a.get("status") == "done" for a in rows):
            self.s.insert("portal_alerts", {"kind": "design_hidden", "club_id": None, "member_id": None, "status": "done",
                                            "payload": {"designNo": number}})
        if not hide:
            for a in rows:
                self.s.update("portal_alerts", a["id"], {"status": "dismissed"})
        return {"ok": True, "hidden": hide}

    EMAIL_LOG_SINCE = _dt.datetime(2026, 12, 10, 4, 17, tzinfo=_dt.timezone.utc)   # Save and email logged from here on

    def _design_log(self, d, cid, reviews, opened, alerts, people, n=4) -> list:
        """The last few things that happened to a design, newest first: saves, emails, their opens (a run of opens by
        the same person on the same version counts once, "Camden opened it (3 times)"), their answers, reminders."""
        name = lambda mid: ((people.get(mid) or {}).get("first_name") or "Someone").strip()
        ev = []
        versions = {d["updated"]} | {r.get("version") for r in reviews if r.get("version")} | {v.get("version") for v in opened if v.get("version")}
        for v in versions:
            if v and parse_iso(v):
                ev.append({"at": v, "text": "You saved a new version" if v == d["updated"] else "You saved a version"})
        run = None
        for v in opened:   # oldest first
            if run and run["mid"] == v.get("member_id") and run["ver"] == v.get("version"):
                run["n"] += 1
                run["at"] = v.get("created_at")
            else:
                run = {"mid": v.get("member_id"), "ver": v.get("version"), "n": 1, "at": v.get("created_at")}
                ev.append(run)
        for e in ev:
            if "mid" in e:
                e["text"] = f"{name(e['mid'])} opened it" + (f" ({e['n']} times)" if e["n"] > 1 else "")
        for r in reviews:
            ev.append({"at": r.get("created_at"), "text": f"{name(r.get('member_id'))} "
                       + ("approved it" if r.get("status") == "approved" else "asked for changes")})
        logged = any(x.get("kind") == "design_emailed" and str((x.get("payload") or {}).get("designNo") or "") == d["number"] for x in alerts)
        for a in alerts:
            p = a.get("payload") or {}
            if a.get("club_id") != cid or str(p.get("designNo") or "") != d["number"]:
                continue
            if a.get("kind") == "design_emailed":
                to = ", ".join(p.get("to") or [])
                ev.append({"at": a.get("created_at"), "text": ("Emailed the updated designs" if p.get("kind") == "changes" else "Emailed the new designs")
                           + (f" to {to}" if to else "")})
            elif a.get("kind") == "design_reminder":
                ev.append({"at": a.get("created_at"), "text": "Sent a reminder"})
            elif a.get("kind") == "design_changes" and a.get("action") == "updated" and a.get("decided_at") and not logged:
                ev.append({"at": a.get("decided_at"), "text": "Emailed them the updated designs"})   # before emails were logged
        ev = [e for e in ev if e.get("at") and parse_iso(e["at"])]
        ev.sort(key=lambda e: parse_iso(e["at"]))
        # a save followed by an email (within 30 minutes, before the next save) is one line: saved and emailed.
        # Emails are only on record from Dec 10, 2026; a save from before then just says it was saved.
        saves = [e for e in ev if e["text"].startswith("You saved")]
        for i, sv in enumerate(saves):
            t0 = parse_iso(sv["at"])
            t1 = min(t0 + _dt.timedelta(minutes=30), parse_iso(saves[i + 1]["at"]) if i + 1 < len(saves) else t0 + _dt.timedelta(minutes=30))
            mail = next((e for e in ev if e["text"].startswith("Emailed") and not e.get("used") and t0 <= parse_iso(e["at"]) <= t1), None)
            if mail:
                mail["used"] = True
                to = mail["text"].split(" to ", 1)[1] if " to " in mail["text"] else ""
                sv["text"] = "You saved and emailed it" + (f" to {to}" if to else "")
            elif t0 >= self.EMAIL_LOG_SINCE:
                sv["text"] = "You saved it, no email"
            else:
                sv["text"] = "You saved it"
        ev = [e for e in ev if not e.get("used")]
        ev.reverse()
        return [{"at": e["at"], "text": e["text"]} for e in ev[:n]]

    def admin_thumb(self, fid, token):
        if self._read_link(token) != {"a": fid}:
            raise PortalError("Not found.", 404)
        return self._picture_bytes(fid, lambda i: (self.studio.download(i), "image/jpeg"))[0]

    # Minimums for every club: at least 6 of each product and 12 of a design; custom art at least 12 of each
    # product and 24 of the design. Past a product's minimum, any number (by 1s).
    MIN_QTY = 6
    RULES = {"product": 6, "design": 12, "customProduct": 12, "customDesign": 24}
    SHAPE_QTY = 24   # a true custom shape: 24 pieces of one product, can't be split across products (Justin, Dec 16)

    def flex_min(self, club):
        return None   # the same minimums for every club (Justin, Dec 1); the min_qty column is no longer used

    def min_qty(self, club) -> int:
        """The smallest quantity of one product this club can order (for messages)."""
        return self.flex_min(club) or self.RULES["product"]

    # Companies with their own deal on top of the standard minimums, by any of their names (club_key, "golf" dropped)
    RULE_OVERRIDES = {
        # Ow&Co: 2 of each product for every design, custom too, then by 1s; no total per design (Justin, Dec 3)
        "owandco": {"product": 2, "design": 2, "customProduct": 2, "customDesign": 2},
        # The Country Club of Farmington (Hedberg Golf): 3 of each product, any design, custom too (Justin, Dec 4)
        "countrycluboffarmington": {"product": 3, "design": 3, "customProduct": 3, "customDesign": 3},
        "countryclubfarmington": {"product": 3, "design": 3, "customProduct": 3, "customDesign": 3},
        # Sedgefield Country Club: custom art at 12 of a design instead of 24 (still 12 of each product) (Justin, Dec 10)
        "sedgefieldcountryclub": {"customDesign": 12},
        "sedgefieldcc": {"customDesign": 12},
        # Oakmont Country Club: every design is 12, split by 6s across products, custom art too (Justin, Dec 27)
        "oakmontcountryclub": {"product": 6, "design": 12, "customProduct": 6, "customDesign": 12},
        "oakmontcc": {"product": 6, "design": 12, "customProduct": 6, "customDesign": 12},
    }

    def _rule_override(self, club) -> dict:
        for n in (club or {}).get("name"), (club or {}).get("studio_name"), (club or {}).get("directory_company"):
            k = club_key(n or "")
            if k.endswith("golf"):
                k = k[:-4]
            if k and k in self.RULE_OVERRIDES:
                return self.RULE_OVERRIDES[k]
            for name, rule in self.RULE_OVERRIDES.items():   # "Hedberg Golf LLC (Country Club of Farmington)"
                if k and len(name) >= 15 and name in k:
                    return rule
        return {}

    def rules_for(self, club) -> dict:
        n = self.flex_min(club)
        if n:
            return {"product": n, "design": 0, "customProduct": n, "customDesign": 0, "flexible": True}
        return {**self.RULES, **self._rule_override(club), "flexible": False}

    def short_of_minimums(self, club, pages, lines):
        """The first quantity rule an order breaks, as a sentence, or None. Only lines with a quantity count."""
        r = self.rules_for(club)
        custom = {pg["letter"]: pg["custom"] if pg.get("custom") is not None else len(pg.get("products") or []) <= 1 for pg in pages}
        anyq = {pg["letter"] for pg in pages if pg.get("anyQty")}   # opened up to any quantity in the Studio
        shapes = {pg["letter"] for pg in pages if pg.get("shape")}   # true custom shapes: 24 of one product, never split
        names = {pg["letter"]: pg.get("name") or f"Design {pg['letter']}" for pg in pages}
        by = {}
        for x in lines:
            if x["reaction"] == "drop" or (x["reaction"] != "love" and x["qty"] <= 0):
                continue
            by.setdefault(x["letter"], []).append(x)
        for letter, xs in by.items():
            if letter in anyq:
                continue
            if letter in shapes:
                n = self.SHAPE_QTY
                if len({x["product"] for x in xs}) > 1:
                    return (f"{names.get(letter, letter)}: a custom shape is {n} pieces of one product. "
                            f"It can't be split across products.")
                if sum(x["qty"] for x in xs) < n:
                    return (f"{names.get(letter, letter)}: a custom shape is at least {n} pieces of one product. "
                            f"It can't be split across products.")
                continue
            c = custom.get(letter, False)
            each, total = (r["customProduct"], r["customDesign"]) if c else (r["product"], r["design"])
            low = next((x for x in xs if x["qty"] < each), None)
            if low:
                return f"{names.get(letter, letter)} {low['product']}: at least {each} of each product."
            # past the minimum, any number (by 1s) is fine (Justin, Dec 3)
            if sum(x["qty"] for x in xs) < total:
                ps = [x["product"] for x in xs] + [q.get("product") for pg in pages if pg["letter"] == letter
                                                   for q in (pg.get("products") or []) if isinstance(q, dict)] + ["Driver", "Fairway"]
                a = ps[0]
                b = next((q for q in ps if q and q != a), "Fairway")
                pl = lambda q: q if q.lower().endswith("s") else q + "s"
                split = (f" It can be split into {each}s across products, like {each} {pl(a)} and {each} {pl(b)}."
                         if total >= each * 2 else f" It can be split across products, with at least {each} of each.")
                return f"{names.get(letter, letter)}: at least {total} in total for this design.{split}"
        return None

    def set_min_qty(self, club_id, n):
        club = self.s.get("portal_clubs", id=club_id)
        if not club:
            raise PortalError("Not found.", 404)
        if n in (None, "", 0, "0"):
            n = None
        else:
            try:
                n = max(1, min(int(n), 500))
            except (TypeError, ValueError):
                raise PortalError("Type a number, or leave it empty for the standard minimums.")
        self.s.update("portal_clubs", club_id, {"min_qty": n})
        return self._admin_club(self.s.get("portal_clubs", id=club_id))
    REACTIONS = ("love", "change", "drop")

    def _thumb_url(self, club, d):
        """The design's list picture: its first design on the product it was sent on, as drawn now (so a redraw shows
        here too; the 'updating' card while it's out of date). The save's own thumbnail only if there are no pictures."""
        pages = self._design_pages(club, d)
        if pages and pages[0]["products"]:
            return pages[0]["products"][0]["url"]
        return self._pic_url(d["thumbId"], self._file_link(club, d["number"], "thumb")) if d.get("thumbId") else None

    def _design_pages(self, club, d):
        """One page per design in the proof (A, B, C...), each with its picture on every product the Studio drew.
        The product it was sent on comes first. Custom art only has its own product (others can be asked for)."""
        pages, cur = {}, self.current_pic_ver()
        for pic in d.get("pictures") or []:
            pg = pages.setdefault(pic["letter"] or "A", {"letter": pic["letter"] or "A", "name": "", "baseProduct": "", "products": []})
            if pic["base"]:
                pg["baseProduct"], pg["name"] = pic["product"], pic["name"] or pg["name"]
            pg["name"] = pg["name"] or pic["name"]
            if pic.get("custom") is not None:   # the Studio says whether it's custom art (older pictures don't)
                pg["custom"] = bool(pic["custom"])
            pg["products"].append({"product": pic["product"], "base": pic["base"],
                                   # out of date: an 'updating' card until the Studio redraws it, never the old design
                                   "url": self.updating_url() if self._pic_stale(d, pic, cur) else self._pic_url(f"{pic['id']}.{pic['mt']}" if pic.get("mt") else pic["id"],
                                                        self._file_link(club, d["number"], f"pic-{pic['id']}") + (f"&v={pic['mt']}" if pic.get("mt") else ""))})
        order = {p: i for i, p in enumerate(STUDIO_PRODUCT_ORDER)}
        for pg in pages.values():
            pg["products"].sort(key=lambda x: (not x["base"], order.get(x["product"], 99), x["product"]))
        anyq = self._any_qty(club, d["number"])   # designs Justin opened up to any quantity (the Studio's box)
        shapes = self._letters_set(club, d["number"], "design_shape")   # true custom shapes (the Studio's box)
        for pg in pages.values():
            pg["anyQty"] = pg["letter"] in anyq
            pg["shape"] = pg["letter"] in shapes and not pg["anyQty"]
        want = self._page_order(club, d["number"])   # Justin's own order (Portal Admin), else A, B, C...
        at = {L: i for i, L in enumerate(want)}
        return sorted(pages.values(), key=lambda pg: (at.get(pg["letter"], len(at)), len(pg["letter"]), pg["letter"]))

    def _page_order(self, club, number) -> list:
        """The order Justin set for a design's pages (letters), newest setting wins; [] for the usual A, B, C..."""
        if not club:
            return []
        rows = [r for r in self.s.find("portal_alerts", club_id=club["id"])
                if r.get("kind") == "design_order" and (r.get("payload") or {}).get("designNo") == number]
        if not rows:
            return []
        last = max(rows, key=lambda r: r.get("created_at") or "")
        return [str(x) for x in (last.get("payload") or {}).get("letters") or []]

    def _any_qty(self, club, number) -> set:
        """Letters of a design's pages the club can order in any quantity (no minimums); newest setting wins."""
        return self._letters_set(club, number, "design_anyqty")

    def _letters_set(self, club, number, kind) -> set:
        """Letters of a design's pages flagged in the Studio (any quantity, custom shape); newest setting wins."""
        if not club:
            return set()
        rows = [r for r in self.s.find("portal_alerts", club_id=club["id"])
                if r.get("kind") == kind and (r.get("payload") or {}).get("designNo") == number]
        if not rows:
            return set()
        last = max(rows, key=lambda r: r.get("created_at") or "")
        return {str(x) for x in (last.get("payload") or {}).get("letters") or []}

    def set_any_qty(self, club_id, number, letters) -> dict:
        """The Studio's 'Any quantity' box on each design: these letters have no minimum in the club's portal."""
        club = self.s.get("portal_clubs", id=club_id)
        if not club:
            raise PortalError("Club not found.", 404)
        letters = sorted({clean(x, 4) for x in (letters or []) if isinstance(x, str)})[:200]
        if set(letters) != self._any_qty(club, clean(number, 20)):
            self.s.insert("portal_alerts", {"kind": "design_anyqty", "club_id": club["id"], "member_id": None, "status": "done",
                                            "payload": {"designNo": clean(number, 20), "letters": letters}})
        return {"number": number, "anyQty": letters}

    def set_shape(self, club_id, number, letters) -> dict:
        """The Studio's 'Custom shape' box: these letters are true custom shapes, 24 of one product, never split."""
        club = self.s.get("portal_clubs", id=club_id)
        if not club:
            raise PortalError("Club not found.", 404)
        letters = sorted({clean(x, 4) for x in (letters or []) if isinstance(x, str)})[:200]
        if set(letters) != self._letters_set(club, clean(number, 20), "design_shape"):
            self.s.insert("portal_alerts", {"kind": "design_shape", "club_id": club["id"], "member_id": None, "status": "done",
                                            "payload": {"designNo": clean(number, 20), "letters": letters}})
        return {"number": number, "shape": letters}

    def admin_design_pages(self, club_id, number) -> dict:
        """A design's pages as the club sees them, in order, with each one's main picture (for arranging them)."""
        club = self.s.get("portal_clubs", id=club_id)
        if not club:
            raise PortalError("Club not found.", 404)
        d = next((x for x in self._club_sessions(club) if x["number"] == number), None)
        if not d:
            raise PortalError("That design isn't in their portal.", 404)
        out = []
        for pg in self._design_pages(club, d):
            base = next((x for x in pg["products"] if x["base"]), pg["products"][0] if pg["products"] else None)
            out.append({"letter": pg["letter"], "name": pg.get("name") or "", "product": (base or {}).get("product") or "",
                        "picUrl": (base or {}).get("url")})
        return {"number": number, "pages": out}

    def set_design_order(self, club_id, number, letters) -> dict:
        club = self.s.get("portal_clubs", id=club_id)
        if not club:
            raise PortalError("Club not found.", 404)
        letters = [clean(x, 4) for x in (letters or []) if isinstance(x, str)][:200]
        self.s.insert("portal_alerts", {"kind": "design_order", "club_id": club["id"], "member_id": None, "status": "done",
                                        "payload": {"designNo": clean(number, 20), "letters": letters}})
        return self.admin_design_pages(club_id, number)

    def _read_link(self, token):
        try:
            return self.pic_ser.loads(token or "")
        except BadSignature:
            pass
        try:
            return self.file_ser.loads(token or "", max_age=LOGO_LINK_HOURS * 3600)
        except (BadSignature, SignatureExpired):
            raise PortalError("Link expired. Reopen the portal.", 403)

    PIC_DIR = "/tmp/jrco-portal-pictures"

    def _public_map(self) -> dict:
        """Drive file id -> its public picture URL (cached five minutes)."""
        at, m = getattr(self, "_pub_cache", (0.0, None))
        if m is not None and time.time() - at > 300 and not getattr(self, "_pub_refreshing", False):
            self._pub_refreshing = True

            def refresh():
                try:
                    self._pub_cache = (time.time(), {r["fid"]: r["url"] for r in self.s.all("portal_pictures")})
                except Exception:
                    log.exception("[portal] picture list refresh failed")
                finally:
                    self._pub_refreshing = False
            threading.Thread(target=refresh, daemon=True).start()
            return m
        if m is None:
            try:
                m = {r["fid"]: r["url"] for r in self.s.all("portal_pictures")} if hasattr(self.s, "all") else {}
            except Exception:
                log.exception("[portal] picture list failed")
                m = m or {}
            self._pub_cache = (time.time(), m)
        return m

    def _publish(self, fid, got):
        if not hasattr(self.s, "put_public") or fid in self._public_map():
            return
        try:
            name = hmac.new(self.secret.encode(), fid.encode(), hashlib.sha256).hexdigest()[:40]
            url = self.s.put_public(f"{name}.jpg" if "jpeg" in got[1] else f"{name}.png", got[0], got[1])
            self.s.upsert("portal_pictures", {"fid": fid, "url": url}, "fid")
            self._public_map()[fid] = url
        except Exception:
            log.exception("[portal] picture publish failed")

    def _pic_url(self, fid, fallback):
        """The fast public copy when there is one; otherwise this server's link (which makes the public copy)."""
        return self._public_map().get(fid) or fallback

    def _picture_bytes(self, fid, fetch, ver=""):
        """A Drive picture from memory, then this server's disk (a day), then Drive. Keeps pages quick.
        ver (the Drive file's modified time): a redrawn picture keeps its Drive id, so every cache is keyed by both."""
        key = f"{fid}.{ver}" if ver else fid
        cache = getattr(self, "_img_cache", None)
        if cache is None:
            cache = self._img_cache = OrderedDict()
        if key in cache:
            cache.move_to_end(key)
            return cache[key]
        path = os.path.join(self.PIC_DIR, re.sub(r"[^A-Za-z0-9_.-]", "", key))
        got = None
        try:
            if os.path.exists(path) and time.time() - os.path.getmtime(path) < 86400:
                with open(path, "rb") as fh:
                    raw = fh.read()
                got = (raw[1:], "image/jpeg" if raw[:1] == b"j" else "image/png")
        except OSError:
            got = None
        if got is None:
            got = fetch(fid)
            if not got:
                return None
            try:
                os.makedirs(self.PIC_DIR, exist_ok=True)
                with open(path, "wb") as fh:
                    fh.write((b"j" if "jpeg" in got[1] else b"p") + got[0])
            except OSError:
                pass
        cache[key] = got
        while sum(len(b) for b, _ in cache.values()) > 30_000_000 and len(cache) > 1:
            cache.popitem(last=False)
        self._publish(key, got)
        return got

    def warm_picture(self, fid, mt, raw):
        """Called as the Studio uploads a portal picture: the first customer to open it gets the fast public copy
        instead of waiting on Drive. mt = the Drive modified time (digits), the same key the portal's links use."""
        try:
            self._picture_bytes(fid, lambda i: (raw, "image/jpeg"), mt)
        except Exception:
            log.exception("[portal] picture warm failed")

    def design_file(self, club_id, number, kind, token):
        if kind == "proof":
            try:
                data = self.file_ser.loads(token or "", max_age=LOGO_LINK_HOURS * 3600)
            except (BadSignature, SignatureExpired):
                raise PortalError("Link expired. Reopen the portal.", 403)
        else:
            data = self._read_link(token)
        if data != {"c": club_id, "n": number, "k": kind} or not (kind in ("thumb", "proof") or kind.startswith("pic-")):
            raise PortalError("Not found.", 404)
        if kind.startswith("pic-"):
            # the signed link names the picture: no club or design-list lookups (they made every picture slow). A
            # picture a later save replaced keeps its Drive id; mt (its modified time) picks the right copy.
            fid, mt = kind[4:], re.sub(r"[^0-9]", "", request.args.get("v", "") if request else "")[:14]
            check = getattr(self.studio, "picture_current", None)
            if check is not None:
                if not check(fid, mt):
                    raise PortalError("Not found.", 404)   # replaced by a later save: the page reloads its list
            else:
                club = self.s.get("portal_clubs", id=club_id)
                d = next((x for x in self._club_sessions(club or {}) if x["number"] == number), None) if club else None
                pic = next((p for p in (d or {}).get("pictures") or [] if p["id"] == fid), None)
                if not pic:
                    raise PortalError("Not found.", 404)
                mt = pic.get("mt", "")
            got = self._picture_bytes(fid, lambda i: (self.studio.download(i), "image/jpeg"), mt)
            if not got:
                raise PortalError("Not found.", 404)
            return got[0], "image/jpeg", {}
        club = self.s.get("portal_clubs", id=club_id)
        d = next((x for x in self._club_sessions(club or {}) if x["number"] == number), None) if club else None
        fid = (d or {}).get("thumbId" if kind == "thumb" else "proofId")
        if not fid:
            raise PortalError("Not found.", 404)
        if kind == "thumb":
            return self._picture_bytes(fid, lambda i: (self.studio.download(i), "image/jpeg"))[0], "image/jpeg", club
        return self.studio.download(fid), "application/pdf", club

    def review_design(self, m, number, action, note, items=None, needed_by=None, reason=None, maybes=None) -> list:
        """The club's answer on a proof. items: one per design page and product they looked at:
        {letter, product, reaction: love|change|drop, qty, note}. 'Approve and order' needs a quantity
        (at least MIN_QTY) on everything they kept; 'Send changes' needs at least one note."""
        club = self._my_club(m)
        if action not in ("approve", "changes"):
            raise PortalError("Unknown choice.")
        note = clean(note, 2000)
        d = next((x for x in self._club_sessions(club) if x["number"] == number), None)
        if not d:
            raise PortalError("We couldn't find that design.", 404)
        pages = self._design_pages(club, d)
        names = {pg["letter"]: pg["name"] for pg in pages}
        lines = []
        for it in (items or [])[:200]:
            if not isinstance(it, dict):
                continue
            product = clean(it.get("product"), 60)
            if not product:
                continue
            reaction = it.get("reaction") if it.get("reaction") in self.REACTIONS else "love"
            letter = clean(it.get("letter"), 4)
            lines.append({"letter": letter, "design": names.get(letter, ""), "product": product, "reaction": reaction,
                          "qty": max(0, min(self._qty(it.get("qty")), 100000)), "note": clean(it.get("note"), 1000),
                          "asked": bool(it.get("asked"))})
        kept = [x for x in lines if x["reaction"] != "drop"]
        needed = _parse_date(needed_by) if needed_by else None
        if action == "approve":
            if not kept and pages:   # proofs sent before product pictures existed can still be approved as a whole
                raise PortalError("Pick at least one product to order.")
            # what they keep as is needs a quantity; a design they want changed can come with one or not
            if kept and not any(x["reaction"] == "love" for x in kept) and pages:
                raise PortalError("Pick at least one design you love as is to order it, or send your changes.")
            short = self.short_of_minimums(club, pages, kept)
            if short:
                raise PortalError(short)
        else:
            if not note and not any(x["note"] or x["reaction"] in ("change", "drop") for x in lines):
                raise PortalError("Tell us what you'd like changed.")
            # quantities typed in on a change request follow the same minimums; an empty quantity is fine
            short = self.short_of_minimums(club, pages, [x for x in kept if x["qty"] > 0])
            if short:
                raise PortalError(short)
        details = {"items": lines, "neededBy": needed, "reason": clean(reason, 200),
                   "maybe": [clean(x, 8) for x in (maybes or []) if isinstance(x, str)][:200]}
        hold = action == "approve" and self.needs_account(club)   # they fill in shipping, billing and tax next
        if hold:
            details["waitingOnAccount"] = True
        self.s.insert("portal_design_reviews", {
            "club_id": club["id"], "design_no": number, "version": d["updated"],
            "status": "approved" if action == "approve" else "changes", "note": note, "member_id": m["id"],
            "details": details})
        if not hold:
            self._alert("design_approved" if action == "approve" else "design_changes", club, m,
                        {"designNo": number, "note": note, "count": d["count"], **details})
        return self.designs(m)

    def order_account(self, m, account) -> dict:
        """Shipping, billing and tax, asked right after a new company approves its first order.
        Files it like the wholesale form (Directory), then sends Justin the approvals that were waiting on it."""
        club = self._my_club(m)
        if not self.needs_account(club):
            return self.me(m)
        acct = self._clean_account(account or {}, m, club["name"])
        stored = {k: v for k, v in acct.items() if k != "fileBase64"}
        club = self.s.update("portal_clubs", club["id"], {
            "account": stored, "account_submitted_at": iso(), "directory_company": club["name"],
            "city": club.get("city") or acct["city"], "state": club.get("state") or acct["state"]}) or club
        self._send_account(acct)
        for r in self.s.find("portal_design_reviews", club_id=club["id"]):
            det = r.get("details") or {}
            if r.get("status") != "approved" or not det.get("waitingOnAccount"):
                continue
            det = {**det, "waitingOnAccount": False}
            self.s.update("portal_design_reviews", r["id"], {"details": det})
            sess = next((x for x in self._club_sessions(club) if x["number"] == r["design_no"]), {})
            who = self.s.get("portal_members", id=r.get("member_id")) or m
            self._alert("design_approved", club, who, {"designNo": r["design_no"], "note": r.get("note") or "",
                                                         "count": sess.get("count"), "newAccount": True, **det})
        return self.me(m)

    # ── the club's orders, from the Production Orders sheet ──
    ORDER_COLS = {
        "number": ("order #", "order", "order number", "order no", "order no."),
        "company": ("company name", "company", "customer", "club"),
        "date": ("date", "order date", "date ordered", "ordered", "date entered"),
        "design": ("design", "design name"),
        "product": ("product",),
        "qty": ("quantity", "qty"),
        "stage": ("stage", "status"),
        "due": ("due date",),
        "ship": ("ship date", "date shipped"),
        "shipped": ("shipped",),
        "rep": ("sales rep", "rep", "referral"),
        "price": ("price",),
        "image": ("preview", "image", "thumbnail", "image url", "image link", "photo", "mockup", "mockup link",
                  "front image", "artwork", "art", "picture", "picture url", "artwork link"),
    }
    DONE_STAGES = ("complete", "completed", "shipped", "done", "delivered")
    DRIVE_ID = re.compile(r"(?:[?&]id=|/d/|/file/d/)([A-Za-z0-9_-]{20,})")
    URL_IN = re.compile(r"https?://[^\s\"')]+")

    def _order_table(self):
        """Every order row as a dict. Fresh for five minutes; after that the last copy is served while a new one
        is read in the background, so a customer never waits on the sheet (only the very first read after a restart)."""
        at, rows = getattr(self, "_orders_cache", (0.0, None))
        if rows is not None:
            if time.time() - at >= 300 and not getattr(self, "_orders_refreshing", False):
                self._orders_refreshing = True

                def refresh():
                    try:
                        self._load_order_table()
                    finally:
                        self._orders_refreshing = False
                threading.Thread(target=refresh, daemon=True).start()
            return rows
        return self._load_order_table()

    def warm(self):
        """Read the order sheet, the Studio's Drive listing and the picture list once, right after a restart."""
        for step in (self._load_order_table, lambda: self.studio and self.studio.sessions(), self._public_map):
            try:
                step()
            except Exception:
                log.exception("[portal] warm up step failed")

    def _load_order_table(self):
        values = []
        if self.read_orders:
            try:
                values = self.read_orders() or []
            except Exception:
                log.exception("[portal] reading orders failed")
        formulas = []
        # The formula view is only needed when pictures exist only as =IMAGE(...) formulas (the Image column
        # normally has the plain Drive link), so it's usually skipped: one sheet read instead of two.
        heads0 = [str(h or "").strip().lower() for h in (values[0] if values else [])]
        img0 = [i for i, h in enumerate(heads0) if h in self.ORDER_COLS["image"]]
        has_links = any(i < len(r) and self._image_ref(r[i]) for r in values[1:200] for i in img0)
        if self.read_orders and values and not has_links:
            try:
                formulas = self.read_orders("FORMULA") or []
            except TypeError:
                formulas = []
            except Exception:
                log.exception("[portal] reading order images failed")
        rows = []
        if len(values) >= 2:
            heads = [str(h or "").strip().lower() for h in values[0]]
            col = {k: next((i for i, h in enumerate(heads) if h in names), None) for k, names in self.ORDER_COLS.items()}
            img_cols = [i for i, h in enumerate(heads) if h in self.ORDER_COLS["image"]]
            cell = lambda row, i: row[i] if i is not None and i < len(row) and row[i] is not None else ""
            for n, row in enumerate(values[1:], start=1):
                company = str(cell(row, col["company"])).strip()
                if not company:
                    continue
                frow = formulas[n] if n < len(formulas) else []
                # Preview is usually =IMAGE(... & REGEXEXTRACT(Y12, ...)) with the real link in the Image column,
                # so take the first cell that actually holds a Drive id or a full picture URL.
                image = ""
                for i in img_cols:
                    for raw in (cell(row, i), cell(frow, i)):
                        raw = str(raw or "")
                        if raw and self._image_ref(raw):
                            image = raw
                            break
                    if image:
                        break
                rows.append({k: cell(row, i) for k, i in col.items() if k != "image"} | {"image": image})
        self._orders_cache = (time.time(), rows)
        return rows

    def _image_ref(self, raw):
        """('drive', id) for a Drive file, ('url', link) for an outside picture, or None."""
        raw = str(raw or "")
        m = self.DRIVE_ID.search(raw)
        if m and ("google" in raw or "drive" in raw):
            return ("drive", m.group(1))
        u = self.URL_IN.search(raw)
        if not u or u.group(0).endswith("=") or "drive.google.com" in u.group(0):
            return None
        return ("url", u.group(0))

    @staticmethod
    def _qty(v):
        try:
            return int(float(str(v).replace(",", "").strip()))
        except Exception:
            return 0

    def _is_club(self, names, company) -> bool:
        """names_match, remembered: the same few hundred company names are checked on every page view."""
        memo = getattr(self, "_match_memo", None)
        if memo is None or len(memo) > 200_000:
            memo = self._match_memo = {}
        key = (names, company)
        if key not in memo:
            memo[key] = any(names_match(company, n) for n in names)
        return memo[key]

    def _club_orders(self, club):
        names = tuple(self._studio_names(club))
        return [r for r in self._order_table() if self._is_club(names, str(r["company"]))]

    def orders(self, m) -> dict:
        """{'open': [...], 'past': [...]} newest first. Customers see Ordered or Shipped, never our internal stages."""
        return self._orders_for(self._my_club(m))

    def admin_order_flats(self, club_id=None) -> list:
        """Past and open orders whose flat can become a 3D picture in the Studio: one club, or every club."""
        clubs = ([self.s.get("portal_clubs", id=club_id)] if club_id
                 else [c for c in self.s.find("portal_clubs") if c["status"] == "approved"])
        clubs = [c for c in clubs if c and not c.get("show_flats")]   # they see their own flats
        made3d = self._order_3d_ids()
        out, seen = [], set()
        for club in filter(None, clubs):
            for r in self._club_orders(club):
                number = str(r["number"]).strip()
                ref = self._image_ref(r["image"])
                if (not number or number in seen or self.is_back(r["product"]) or not ref or ref[0] != "drive"
                        or not self.HEADCOVER.search(str(r["product"] or ""))):
                    continue
                seen.add(number)
                out.append({"number": number, "club": club["name"], "design": str(r["design"] or ""),
                            "product": str(r["product"] or ""), "fileId": ref[1], "has3d": number in made3d})
        return out

    def admin_club_orders(self, club_id) -> dict:
        """Exactly what the club sees on its orders screens, for Justin."""
        club = self.s.get("portal_clubs", id=club_id)
        if not club:
            raise PortalError("Club not found.", 404)
        return self._orders_for(club)

    PART_WORDS = re.compile(r"\s+(full|front|back)$", re.I)
    PRODUCT_FIXES = {"barrell": "Barrel", "yardagebook": "Yardage Book", "needle point": "Needlepoint"}

    @classmethod
    def product_label(cls, raw) -> str:
        """What the customer calls it: 'Driver Full' and 'Driver Front' are just 'Driver'.
        Our own sewing parts and the private label prefix (Ow&Co, MackMade) stay internal."""
        name = re.sub(r"\s+", " ", str(raw or "")).strip()
        name = re.sub(r"^(ow&co\.?|mackmade)\s+", "", name, flags=re.I)
        name = cls.PART_WORDS.sub("", name)
        for bad, good in cls.PRODUCT_FIXES.items():
            name = re.sub(bad, good, name, flags=re.I)
        return name

    @classmethod
    def is_back(cls, product, design="") -> bool:
        """Backs are sewn to a front and ordered with it, so the front's line is the customer's order."""
        return bool(re.search(r"\bback$", str(product or "").strip(), re.I))

    def _studio_3d_by_order(self, club) -> dict:
        """order number -> link to the 3D picture of the Studio design it was made from.
        The sheet's Image column is the flat cut layout, which customers never see."""
        found = {}
        try:
            sessions = self._club_sessions(club) if self.studio else []
        except Exception:
            log.exception("[portal] studio sessions for order pictures failed")
            sessions = []
        for d in sessions:
            for letter, order_no in (d.get("orders") or {}).items():
                pics = [p for p in d.get("pictures") or [] if p["letter"] == letter]
                pic = next((p for p in pics if p["base"]), pics[0] if pics else None)
                if pic:
                    found[str(order_no).strip()] = self._pic_url(f"{pic['id']}.{pic['mt']}" if pic.get("mt") else pic["id"],
                                                                 self._file_link(club, d["number"], f"pic-{pic['id']}") + (f"&v={pic['mt']}" if pic.get("mt") else ""))
        return found

    HEADCOVER = re.compile(r"\b(driver|fairway|hybrid|utility|blade|mallet|putter|barrel)\b", re.I)

    def _order_3d_ids(self) -> dict:
        try:
            return self.studio.order_3d() if self.studio and hasattr(self.studio, "order_3d") else {}
        except Exception:
            log.exception("[portal] order 3D pictures failed")
            return {}

    def _orders_for(self, club) -> dict:
        out = {"open": [], "past": []}
        flats = bool(club.get("show_flats"))   # their own patterns: our 3D would be wrong, so their flats
        pictures = {} if flats else self._studio_3d_by_order(club)
        made3d = {} if flats else self._order_3d_ids()
        for r in self._club_orders(club):
            number = str(r["number"]).strip()
            if not number or self.is_back(r["product"]):
                continue
            stage = str(r["stage"] or "").strip().lower()
            qty = self._qty(r["qty"])
            done = stage in self.DONE_STAGES or (qty > 0 and self._qty(r["shipped"]) >= qty)
            ref = self._image_ref(r["image"])
            # ORDERED (or blank) means it hasn't hit a machine yet; embroidery and every stage after is production.
            status = "shipped" if done else ("ordered" if stage in ("", "ordered") else "production")
            item = {
                "number": number, "date": _parse_date(r["date"]),
                "design": self.PART_WORDS.sub("", str(r["design"] or "").strip()),
                "product": self.product_label(r["product"]), "quantity": qty,
                "status": status,
                "shipDate": _parse_date(r["ship"]) if done else None,
                # Customers only ever see headcovers in 3D: the Studio design's picture, or the 3D picture made from
                # the order's flat. Towels, belts and the like have no 3D, so they keep the sheet's picture.
                "imageUrl": pictures.get(number) or (
                    self._pic_url(made3d[number], self._order_image_link(club, number)) if number in made3d
                    else None if not flats and self.HEADCOVER.search(str(r["product"] or ""))
                    else self._pic_url(ref[1], self._order_image_link(club, number)) if ref and ref[0] == "drive"
                    else ref[1] if ref else None),
            }
            out["past" if done else "open"].append(item)
        key = lambda o: (o["date"] or "", o["number"])
        out["open"].sort(key=key, reverse=True)
        out["past"].sort(key=key, reverse=True)
        return out

    def _order_image_link(self, club, number):
        t = self.pic_ser.dumps({"c": club["id"], "o": number})
        safe_no = urllib.parse.quote(number, safe="")
        # flats get their own link, so a browser that saved the 3D picture for this order doesn't keep showing it
        flat = "&v=flat" if club.get("show_flats") else ""
        return f"{self.api_url}/api/portal/order-image/{club['id']}/{safe_no}?t={t}{flat}"

    def order_image(self, club_id, number, token):
        data = self._read_link(token)
        if data != {"c": club_id, "o": number}:
            raise PortalError("Not found.", 404)
        club = self.s.get("portal_clubs", id=club_id)
        row = next((r for r in self._club_orders(club) if str(r["number"]).strip() == number), None) if club else None
        flats = bool((club or {}).get("show_flats"))
        three_d = self._order_3d_ids().get(number) if row and not flats else None
        ref = ("drive", three_d) if three_d else self._image_ref((row or {}).get("image"))
        if (not ref or ref[0] != "drive" or not self.studio
                or (not three_d and not flats and self.HEADCOVER.search(str((row or {}).get("product") or "")))):   # no headcover flats
            raise PortalError("Not found.", 404)
        got = self._picture_bytes(ref[1], lambda i: self.studio.image(i) if hasattr(self.studio, "image") else None)
        if not got:
            raise PortalError("Not found.", 404)
        return got

    def reorder(self, m, number, quantity, note) -> dict:
        """A one tap reorder: Justin gets it in his inbox and by email, and confirms with them."""
        club = self._my_club(m)
        row = next((r for r in self._club_orders(club) if str(r["number"]).strip() == str(number)), None)
        if not row:
            raise PortalError("We couldn't find that order.", 404)
        qty = self._qty(quantity)
        if qty < 1:
            raise PortalError("How many would you like?")
        self._alert("reorder", club, m, {"orderNo": str(number), "quantity": qty, "note": clean(note, 1000),
                                         "design": str(row["design"] or ""), "product": str(row["product"] or ""),
                                         "lastQuantity": self._qty(row["qty"])})
        return {"sent": True}

    # ── importing existing customers from the Directory (Justin reviews the list first) ──
    RETAIL_WORDS = re.compile(r"\b(shopify|retail|individual|personal|test|sample|etsy|amazon|ebay)\b", re.I)
    CLUB_WORDS = re.compile(r"(club|country|golf|\bcc\b|\bgc\b|links|national|resort|course|plantation|preserve)", re.I)

    def _directory_rows(self):
        values = self.read_directory() if self.read_directory else []
        if not values or len(values) < 2:
            return []
        headers = [str(h or "").strip() for h in values[0]]
        out = []
        for row in values[1:]:
            d = {h: (str(row[i]).strip() if i < len(row) and row[i] is not None else "") for i, h in enumerate(headers) if h}
            if d.get("Company Name"):
                out.append(d)
        return out

    def _last_orders(self):
        """Company -> newest order date (ISO), from the order sheet. Column names found by meaning."""
        if not self.read_orders:
            return {}
        try:
            values = self.read_orders() or []
        except Exception:
            log.exception("[portal] reading orders failed")
            return {}
        if len(values) < 2:
            return {}
        heads = [str(h or "").strip().lower() for h in values[0]]
        ci = next((i for i, h in enumerate(heads) if h in ("company name", "company", "customer", "club")), None)
        di = next((i for i, h in enumerate(heads) if h in ("date", "order date", "date ordered", "ordered", "date entered")), None)
        if ci is None or di is None:
            return {}
        best = {}
        for row in values[1:]:
            c = str(row[ci]).strip() if ci < len(row) else ""
            d = _parse_date(row[di] if di < len(row) else "")
            if c and d and (club_key(c) not in best or d > best[club_key(c)]):
                best[club_key(c)] = d
        return best

    @staticmethod
    def _account_from_row(d):
        g = lambda *ks: next((d.get(k) for k in ks if d.get(k)), "")
        same = str(g("Billing Same as Shipping")).strip().lower() in ("yes", "y", "true", "1", "same")
        pay_raw = g("Payment preference", "Payment Preference").lower()
        pay = "credit_card" if "card" in pay_raw else "bank" if ("bank" in pay_raw or "ach" in pay_raw or "wire" in pay_raw) else \
            "mail_check" if "check" in pay_raw else ""
        return {
            "company": d.get("Company Name", ""), "firstName": g("Contact First Name"), "lastName": g("Contact Last Name"),
            "shipAddr1": g("Shipping Street Address 1", "Street Address 1"), "shipAddr2": g("Shipping Street Address 2", "Street Address 2"),
            "shipAddr3": g("Shipping Address 3", "Street Address 3"), "city": g("Shipping City", "City"),
            "state": g("Shipping State", "State").upper()[:2], "zip": g("Shipping Zip", "Shipping Zip Code", "Zip Code"),
            "shipEmail": (emails_in(g("Shipping Email", "Contact Email Address")) or [""])[0],
            "shipPhone": norm_phone(g("Shipping Phone", "Phone Number")),
            "billingSame": "yes" if same else "no",
            "billFirst": g("Billing First Name"), "billLast": g("Billing Last Name"),
            "billAddr1": g("Billing Street Address 1"), "billAddr2": g("Billing Street Address 2"),
            "billAddr3": g("Billing Street Address 3"), "billCity": g("Billing City"),
            "billState": g("Billing State").upper()[:2], "billZip": g("Billing Zip", "Billing Zip Code"),
            "billPhone": norm_phone(g("Billing Phone", "Phone Number")),
            **{f"billEmail{i + 1}": e for i, e in enumerate(
                (emails_in(g("Billing Email 1", "Contact Email Address"), g("Billing Email 2"), g("Billing Email 3")) + ["", "", ""])[:3])},
            "paymentPreference": pay, "fromDirectory": True,
        }

    BILLING_INBOX = re.compile(r"^(ap|accounting|accounts?payable|payables?|invoices?|clubinvoices?|billing|bills|finance|"
                               r"bookkeep\w*|receivables?|athbusinessoffice|businessoffice|controller|purchasing)\b", re.I)

    SHARED_INBOX = re.compile(r"^(golf\w*|pro\w*shop|shop|store|pro|info|hello|contact|office|sales|orders?|merch\w*|"
                              r"retail|receiving|\w*-receiving|admin|team|staff|clubhouse|golfhouse)$", re.I)

    @staticmethod
    def _name_fits(email, first, last) -> bool:
        """Does this address belong to the named contact? jdouglas@, jordan.douglas@, jordan@, douglasj@ all fit."""
        local = re.sub(r"[^a-z]", "", email.split("@")[0].lower())
        f = re.sub(r"[^a-z]", "", (first or "").lower())
        l = re.sub(r"[^a-z]", "", (last or "").lower())
        if not local or not (f or l):
            return False
        return bool((len(l) >= 3 and l in local) or (len(f) >= 3 and local.startswith(f))
                    or (f and l and local in (f[0] + l, f + l[0], l + f[0]))
                    # initials: dh@ for Doug Hardman, cnk@ for Christina Klejka, alvoakmont@ for Annie Vanzant
                    or (f and l and local[0] == f[0] and l[0] in local[1:3]))

    def _row_people(self, d) -> dict:
        """Sort a customer's emails into who gets a login.
        buyer: the address that matches the contact's name, else the first one that isn't an accounting inbox.
        named: True only when the contact's name really belongs to the buyer address, so we never put
        Jordan Douglas's name on someone else's login. Accounting inboxes stay billing contacts, no login."""
        emails = (emails_in(d.get("Contact Email Address")) or emails_in(d.get("Shipping Email"))
                  or emails_in(d.get("Billing Email 1")))
        first, last = d.get("Contact First Name"), d.get("Contact Last Name")
        billing = [e for e in emails if self.BILLING_INBOX.match(e.split("@")[0])]
        people = [e for e in emails if e not in billing]
        fit = next((e for e in people if self._name_fits(e, first, last)), "")
        # One personal-looking address and nothing else (bbarron@ for Brooke Weaver, hp@ for Preston Cole):
        # the Directory has been checked, so the name goes with it. Shared inboxes (golfshop@, shop@) never get a name.
        if not fit and len(emails) == 1 and people and not self.SHARED_INBOX.match(people[0].split("@")[0]):
            fit = people[0]
        buyer = fit or (people[0] if people else (emails[0] if emails else ""))
        return {"buyer": buyer, "named": bool(fit), "others": [e for e in people if e != buyer],
                "billingOnly": [e for e in billing if e != buyer]}

    def import_candidates(self) -> list:
        rows = self._directory_rows()
        last = self._last_orders()
        clubs = self.s.find("portal_clubs")
        members = self.s.find("portal_members")
        out = []
        for d in rows:
            name = d["Company Name"]
            ppl = self._row_people(d)
            email = ppl["buyer"]
            acct = self._account_from_row(d)
            existing = next((c for c in clubs if c["status"] in ("approved", "pending") and
                             (names_match(c.get("name") or "", name) or names_match(c.get("directory_company") or "", name))), None)
            missing = [label for ok, label in ((email, "buyer email"), (acct["shipAddr1"] and acct["city"] and acct["zip"], "shipping address"),
                                               (acct["billEmail1"], "billing email"), (acct["paymentPreference"], "payment preference")) if not ok]
            last_order = last.get(club_key(name))
            person_name = " ".join(x for x in (d.get("Contact First Name"), d.get("Contact Last Name")) if x).strip()
            # A person's name as the company only counts as retail with a personal email (gmail, mac...).
            retail = bool(self.RETAIL_WORDS.search(name)) or bool(
                person_name and club_key(person_name) == club_key(name) and email_domain(email) in FREE_DOMAINS)
            looks_club = bool(self.CLUB_WORDS.search(name))
            taken = email and any(m["email"] == email and m["status"] != "removed" and m.get("club_id") for m in members)
            if existing:
                suggest, why = False, "Already has a portal account"
            elif not email:
                suggest, why = False, "No buyer email on file"
            elif taken:
                suggest, why = False, "That email is already on another account"
            elif retail:
                suggest, why = False, "Looks like a retail or one-off buyer"
            elif self.BILLING_INBOX.match(email.split("@")[0]):
                suggest, why = False, "Only an accounting email on file"
            else:
                suggest, why = True, ("Golf club" if looks_club else "Wholesale customer")
            out.append({"company": name, "contact": person_name, "email": email, "others": ppl["others"],
                        "contactFits": ppl["named"] or not person_name, "billingOnly": ppl["billingOnly"],
                        "billingLogin": bool(email and self.BILLING_INBOX.match(email.split("@")[0])),
                        "city": acct["city"], "state": acct["state"], "lastOrder": last_order,
                        "missing": missing, "suggest": suggest, "why": why, "hasAccount": bool(existing)})
        out.sort(key=lambda r: (not r["suggest"], r["hasAccount"], r["company"].lower()))
        return out

    def import_customers(self, companies) -> dict:
        """Create approved club accounts (with a ready login for the buyer) for the chosen Directory customers.
        Nothing is emailed: Justin sends the launch invite separately when he's ready."""
        wanted = {club_key(c) for c in (companies or []) if c}
        rows = [d for d in self._directory_rows() if club_key(d["Company Name"]) in wanted]
        made, skipped = [], []
        for d in rows:
            name = d["Company Name"]
            ppl = self._row_people(d)
            email = ppl["buyer"]
            if any(c["status"] in ("approved", "pending") and (names_match(c.get("name") or "", name) or
                                                               names_match(c.get("directory_company") or "", name))
                   for c in self.s.find("portal_clubs")):
                skipped.append({"company": name, "why": "Already has a portal account"})
                continue
            if not email:
                skipped.append({"company": name, "why": "No buyer email"})
                continue
            existing_m = self._active_or_latest(email)
            if existing_m and existing_m["status"] != "removed" and existing_m.get("club_id"):
                skipped.append({"company": name, "why": "That email is already on another account"})
                continue
            acct = self._account_from_row(d)
            domain = email_domain(email)
            club = self.s.insert("portal_clubs", {
                "name": name, "name_key": club_key(name), "status": "approved", "approved_at": iso(),
                "city": acct["city"], "state": acct["state"] if acct["state"] in STATES else None,
                "email_domain": domain if is_club_domain(domain) else None,
                "account": acct, "logos": [], "interests": [], "buy_seasons": [],
                "studio_name": name, "directory_company": name, "imported_at": iso(),
            })
            fields = {"club_id": club["id"], "status": "invited", "joined_via": "import"}
            if ppl["named"]:   # only when the Directory name really is this address; otherwise they type it at first sign in
                fields.update({"first_name": d.get("Contact First Name") or None, "last_name": d.get("Contact Last Name") or None,
                               "phone": norm_phone(d.get("Phone Number")) or None})
            if existing_m and existing_m["status"] == "new" and not existing_m.get("club_id"):
                self.s.update("portal_members", existing_m["id"], fields)
            else:
                self.s.insert("portal_members", {"email": email, "session_version": 1, **fields})
            # Coworkers listed in the same Directory cell get their own login on the same club.
            for other in ppl["others"]:
                om = self._active_or_latest(other)
                if om and om["status"] != "removed" and om.get("club_id"):
                    continue
                ofields = {"club_id": club["id"], "status": "invited", "joined_via": "import"}
                if om and om["status"] == "new" and not om.get("club_id"):
                    self.s.update("portal_members", om["id"], ofields)
                else:
                    self.s.insert("portal_members", {"email": other, "session_version": 1, **ofields})
            made.append({"company": name, "email": email, "others": ppl["others"]})
        return {"created": made, "skipped": skipped}

    TEST_NAMES = re.compile(r"^(test|testing|demo|sample|jr|jr & co\.?|jr&co)\b", re.I)

    def studio_company_sent(self, name):
        """Designs went out from the Studio: make sure the company is in the portal, so they're ready to share.
        A company already in the Directory is an existing customer (no account form); a new one fills it in when they order."""
        name = clean(name, 120)
        if not name or len(name) < 4 or self.TEST_NAMES.match(name):
            return None
        for c in self.s.find("portal_clubs"):
            if c["status"] in ("approved", "pending") and self._is_club(tuple(self._studio_names(c)), name):
                return c
        directory = self._directory_match(name, None, None)
        return self.s.insert("portal_clubs", {
            "name": name, "name_key": club_key(name), "status": "approved", "approved_at": iso(),
            "account": {}, "logos": [], "interests": [], "buy_seasons": [],
            "studio_name": name, "directory_company": (directory or {}).get("company"),
        })

    def admin_add_person(self, club_id, first, last, email):
        """Justin gives someone at a company a login. Nothing is emailed; they sign in with their email when he sends the link."""
        club = self.s.get("portal_clubs", id=club_id)
        if not club:
            raise PortalError("Club not found.", 404)
        email = norm_email(email)
        if not email:
            raise PortalError("Add their email.")
        existing = self._active_or_latest(email)
        if existing and existing["status"] != "removed" and existing.get("club_id"):
            if existing["club_id"] == club["id"]:
                raise PortalError("They're already on this club.")
            raise PortalError("That email is already on another club.")
        fields = {"club_id": club["id"], "status": "invited", "joined_via": "admin",
                  "first_name": clean(first, 60) or None, "last_name": clean(last, 60) or None}
        if existing and existing["status"] == "new" and not existing.get("club_id"):
            self.s.update("portal_members", existing["id"], fields)
        else:
            self.s.insert("portal_members", {"email": email, "session_version": 1, **fields})
        return self._admin_club(self.s.get("portal_clubs", id=club["id"]))

    def set_studio_name(self, club_id, name):
        club = self.s.get("portal_clubs", id=club_id)
        if not club:
            raise PortalError("Not found.", 404)
        self.s.update("portal_clubs", club_id, {"studio_name": clean(name, 120) or None})
        return self._admin_club(self.s.get("portal_clubs", id=club_id))

    # ── team ──
    def members(self, m) -> list:
        club = self._my_club(m)
        rows = [r for r in self.s.find("portal_members", club_id=club["id"]) if r["status"] != "removed"]
        rows.sort(key=lambda r: (r["status"] != "active", r.get("first_name") or r["email"]))
        return [self._public_member(r) for r in rows]

    def invite(self, m, raw_email) -> dict:
        """Anyone active at the club can add a coworker (they confirm it gives buying authority)."""
        club = self._my_club(m)
        email = norm_email(raw_email)
        if not email:
            raise PortalError("Enter a valid email address.")
        existing = self._active_or_latest(email)
        if existing and existing["status"] != "removed" and existing.get("club_id") == club["id"]:
            raise PortalError("They're already on your account.")
        if existing and existing["status"] in ("active", "pending", "invited") and existing.get("club_id"):
            raise PortalError("That email is already connected to another account. Ask them to contact us.")
        same_domain = club.get("email_domain") and email_domain(email) == club["email_domain"]
        status = "invited" if same_domain else "pending"
        fields = {"club_id": club["id"], "status": status, "invited_by": m["id"], "joined_via": "invite"}
        if existing and existing["status"] == "new" and not existing.get("club_id"):
            new = self.s.update("portal_members", existing["id"], fields)
        else:
            new = self.s.insert("portal_members", {"email": email, "session_version": 1, **fields})
        inviter = f"{m.get('first_name') or ''} {m.get('last_name') or ''}".strip() or m["email"]
        if same_domain:
            self._send_invite(new, club, inviter)
        else:
            self._alert("outside_invite", club, new, {"invitedBy": inviter})
        return {"member": self._public_member(new), "needsApproval": not same_domain}

    def _send_invite(self, member, club, inviter):
        link = self.portal_url
        inner = (para(f"{html.escape(inviter)} added you to <b>{html.escape(club['name'])}</b> on the JR &amp; Co. "
                      "Client Portal. Design, approve and track your club's headcovers in one place.") +
                 button(link, "Open the portal") +
                 f'<p style="font-size:13px;color:#666;margin:16px 0 0">Sign in with {html.escape(member["email"])}.</p>')
        self.signed_mail(member["email"], f"You've been added to {club['name']} on JR & Co.", "You're in", inner,
                  f"{inviter} added you to {club['name']} on the {NAME}. Sign in at {link} with {member['email']}.")

    def remove(self, m, member_id) -> list:
        club = self._my_club(m)
        if member_id != m["id"] and not self._can_manage(m, club):
            raise PortalError("Only your director of golf, head pro or GM can remove people.", 403)
        target = self.s.get("portal_members", id=member_id)
        if not target or target.get("club_id") != club["id"]:
            raise PortalError("We couldn't find that person.", 404)
        self._remove_member(target, by=m["id"])
        return self.members(m) if member_id != m["id"] else []

    def _remove_member(self, target, by="justin"):
        self.s.update("portal_members", target["id"], {
            "status": "removed", "removed_at": iso(), "removed_by": by,
            "session_version": (target.get("session_version") or 1) + 1})

    # ── alerts / Justin's inbox ──
    def _alert(self, kind, club, member, payload):
        alert = self.s.insert("portal_alerts", {
            "kind": kind, "club_id": club["id"] if club else None,
            "member_id": member["id"] if member else None, "payload": payload, "status": "open"})
        try:
            self._email_alert(alert, club, member)
        except Exception:
            log.exception("[portal] alert email failed")
        return alert

    def decision_link(self, alert_id, action) -> str:
        t = self.link_ser.dumps({"a": alert_id, "x": action})
        return f"{self.api_url}/portal-decide/{t}"

    def _email_alert(self, alert, club, m):
        m = m or {}
        who = f"{m.get('first_name') or ''} {m.get('last_name') or ''}".strip() or m.get("email", "")
        role = m.get("role") or "role not given yet"
        cname = html.escape((club or {}).get("name", ""))
        kind = alert["kind"]
        p = alert.get("payload") or {}
        claim = p.get("claim") or {}
        where = ", ".join(x for x in (claim.get("city"), claim.get("state")) if x)
        rows = []
        buttons = ""
        if kind == "new_club":
            subj = f"New club wants in: {club['name']}"
            line = f"{html.escape(who)} ({html.escape(role)}, {html.escape(m.get('email', ''))}) set up <b>{cname}</b>."
            rows.append(("Location", where))
            d = p.get("directoryMatch")
            rows.append(("In your Directory", f"Yes: {d['company']} ({d.get('city') or ''} {d.get('state') or ''})".strip()
                         if d else "No match found"))
            rows.append(("Account details", "Sent to your Directory" if p.get("accountSubmitted")
                         else "Skipped (says the club already has an account)" if claim.get("hasAccount") else "None"))
            buttons = button(self.decision_link(alert["id"], "approve"), "Approve club") + \
                button(self.decision_link(alert["id"], "decline"), "Decline", dark=False)
        elif kind in ("outside_invite", "join_request"):
            subj = f"Approve {m.get('email', '')} for {club['name']}?"
            if kind == "outside_invite":
                line = f"{html.escape(who)} was invited to <b>{cname}</b> by {html.escape(p.get('invitedBy') or 'a coworker')}. Their email isn't a club address."
            elif m.get("joined_via") == "qr" and not claim:
                line = (f"{html.escape(who)} {html.escape(p.get('how') or 'scanned a QR code')} for <b>{cname}</b>. "
                        "Their email isn't the club's, so they're waiting on you.")
                rows += [("Email", m.get("email", "")), ("Mobile", (lambda d: f"{d[:3]}.{d[3:6]}.{d[6:]}" if len(d) == 10 else d)(m.get("phone") or ""))]
            else:
                line = f"{html.escape(who)} ({html.escape(role)}) says they work at <b>{cname}</b>."
                if claim:
                    rows.append(("They typed", f"{claim.get('name', '')} in {where}"))
            buttons = button(self.decision_link(alert["id"], "approve"), "Let them in") + \
                button(self.decision_link(alert["id"], "decline"), "Decline", dark=False)
        elif kind == "moved":
            subj = f"{who or m.get('email')} moved to {club['name']}"
            line = (f"{html.escape(who)} moved from {html.escape(p.get('fromClub') or 'another club')} to <b>{cname}</b>. "
                    f"{html.escape(p.get('fromClub') or 'Their old club')} has someone new to win over.")
        elif kind == "new_member":
            subj = f"New person at {club['name']}: {who or m.get('email')}"
            line = f"{html.escape(who or m.get('email', ''))} joined <b>{cname}</b> ({html.escape(p.get('how') or 'joined')})."
            buttons = button(self.decision_link(alert["id"], "remove"), "That's not right, remove them", dark=False)
        elif kind == "inactive":
            subj = f"{who or m.get('email')} at {club['name']} hasn't signed in for 6 months"
            line = "Keep them, or remove their access."
            buttons = button(self.decision_link(alert["id"], "dismiss"), "Keep") + \
                button(self.decision_link(alert["id"], "remove"), "Remove", dark=False)
        elif kind in ("design_approved", "design_changes"):
            no = html.escape(p.get("designNo") or "")
            if kind == "design_approved":
                total = sum(x.get("qty") or 0 for x in p.get("items") or [] if x.get("reaction") != "drop")
                subj = f"{club['name']} approved {p.get('designNo')}" + (f": {total} pieces" if total else "")
                line = (f"{html.escape(who)} approved design <b>{no}</b> for <b>{cname}</b> and wants to order. "
                        "Confirm it with them and enter the order.")
                if p.get("newAccount"):
                    line += ("<br>They're a new customer. Their shipping, billing and tax exempt form came in with this "
                             "and went to the Directory.")
            else:
                subj = f"{club['name']} wants changes to {p.get('designNo')}"
                line = (f"{html.escape(who)} asked for changes to design <b>{no}</b> for <b>{cname}</b>."
                        "<br>Open it in the Headcover Studio by its number, make the changes and save. "
                        "The new version shows up in their portal on its own.")
            if p.get("note"):
                line += (f'<span style="display:block;margin-top:10px;padding:12px 14px;background:#f4f4f2;border-left:3px solid #000">'
                         f"{html.escape(p['note'])}</span>")
            work = p.get("items") or []
            if work:
                cell = 'style="padding:7px 8px;border-bottom:1px solid #e6e6e3;text-align:left;vertical-align:top"'
                word = {"love": "Keep", "change": "Change", "drop": "Not for us"}
                body_rows = "".join(
                    f"<tr><td {cell}>{html.escape((x.get('letter') or '') + (' ' + x['design'] if x.get('design') else ''))}</td>"
                    f"<td {cell}>{html.escape(x.get('product') or '')}{' (asked for)' if x.get('asked') else ''}</td>"
                    f"<td {cell}>{word.get(x.get('reaction'), '')}</td>"
                    f"<td {cell}>{'' if x.get('reaction') == 'drop' else (x.get('qty') or '')}</td>"
                    f"<td {cell}>{html.escape(x.get('note') or '')}</td></tr>" for x in work)
                line += (f'<table style="border-collapse:collapse;width:100%;margin-top:14px;font-size:14px">'
                         f"<tr><th {cell}>Design</th><th {cell}>Product</th><th {cell}>Choice</th><th {cell}>Qty</th><th {cell}>Note</th></tr>"
                         f"{body_rows}</table>")
            if p.get("neededBy"):
                rows += [("Needed by", p["neededBy"] + (f" ({p['reason']})" if p.get("reason") else ""))]
            # straight into the Studio with this design open and their request beside it
            base = re.sub(r"/portal-admin/?$", "", self.admin_url)
            studio = (f"{base}/headcover-studio?design={urllib.parse.quote(str(p.get('designNo') or ''))}"
                      f"&alert={urllib.parse.quote(str(alert['id']))}")
            buttons = button(studio, "Open in the Studio")
        elif kind == "reorder":
            subj = f"Reorder from {club['name']}: {p.get('quantity')} x {p.get('design') or p.get('orderNo')}"
            line = (f"{html.escape(who)} at <b>{cname}</b> wants to reorder <b>{html.escape(p.get('design') or '')}</b> "
                    f"({html.escape(p.get('product') or '')}), from order #{html.escape(str(p.get('orderNo') or ''))}.")
            rows += [("Quantity", str(p.get("quantity"))), ("Last time", str(p.get("lastQuantity") or "")),
                     ("Their note", p.get("note") or "None"), ("Email", m.get("email", ""))]
        elif kind == "design_reply":
            subj = f"{club['name']} replied on {p.get('designNo')}"
            line = (f"{html.escape(who)} at <b>{cname}</b> replied on design <b>{html.escape(p.get('designNo') or '')}</b>"
                    + (f" ({html.escape(p.get('letter') or '')} {html.escape(p.get('design') or '')})" if p.get("letter") else "") + "."
                    f'<span style="display:block;margin-top:10px;padding:12px 14px;background:#f4f4f2;border-left:3px solid #000">'
                    f"{html.escape(p.get('text') or '')}</span>")
            studio = (f"{re.sub(r'/portal-admin/?$', '', self.admin_url)}/headcover-studio?design={urllib.parse.quote(str(p.get('designNo') or ''))}"
                      f"&alert=latest")
            buttons = button(studio, "Open in the Studio")
        elif kind == "club_updated":
            subj = f"{club['name']} updated their account details"
            synced = p.get("synced") or ""
            line = (f"{html.escape(who)} changed {html.escape(', '.join(p.get('changes') or []))}. "
                    + (f"Updated in {html.escape(synced)}." if synced in ("Directory, Supabase and QuickBooks", "Directory and Supabase")
                       else "It couldn't be updated in the Directory automatically, so update it by hand."))
        else:
            return
        table = ""
        if rows:
            table = '<table style="border-collapse:collapse;margin:4px 0 16px;font-size:14px">' + "".join(
                f'<tr><td style="padding:4px 14px 4px 0;color:#666">{html.escape(k)}</td><td style="padding:4px 0">{html.escape(v or "")}</td></tr>'
                for k, v in rows) + "</table>"
        inner = para(line) + table + buttons + \
            f'<p style="margin:18px 0 0">{button(self.admin_url, "Open the portal inbox", dark=False)}</p>'
        # a club's changes or reply on a design: their sales rep is CC'd so he knows where it stands
        cc = self._rep_cc(club) if kind in ("design_changes", "design_reply") else None
        self.mail(self.admin_email, subj, subj, inner, re.sub("<[^>]+>", "", line) + f"\n{self.admin_url}", cc=cc or None)

    def inbox(self, design_no=None) -> list:
        # design_no: that design's answers from the club, closed ones too (to open the session sorted by them again)
        alerts = ([a for a in self.s.find("portal_alerts") if a.get("kind") in ("design_changes", "design_approved")
                   and str((a.get("payload") or {}).get("designNo") or "") == str(design_no)]
                  if design_no else self.s.find("portal_alerts", status="open"))
        alerts.sort(key=lambda a: a.get("created_at") or "", reverse=True)
        out = []
        clubs = {c["id"]: c for c in self.s.find("portal_clubs")}
        for a in alerts:
            m = self.s.get("portal_members", id=a["member_id"]) if a.get("member_id") else None
            c = clubs.get(a.get("club_id"))
            out.append({"id": a["id"], "kind": a["kind"], "createdAt": a.get("created_at"), "status": a.get("status"),
                        "payload": a.get("payload") or {},
                        "club": self._admin_club(c) if c else None,
                        "member": self._public_member(m) if m else None})
        return out

    def _admin_club(self, c):
        out = self._public_club(c)
        out["ship_to"] = {"city": c.get("city"), "state": c.get("state")}
        out["showFlats"] = bool(c.get("show_flats"))
        return out

    def set_show_flats(self, club_id, on):
        """Companies with their own patterns (Ow&Co) see their flat layouts; everyone else sees 3D."""
        club = self.s.get("portal_clubs", id=club_id)
        if not club:
            raise PortalError("Not found.", 404)
        self.s.update("portal_clubs", club_id, {"show_flats": bool(on)})
        return self._admin_club(self.s.get("portal_clubs", id=club_id))

    def decide(self, alert_id, action, by="justin") -> dict:
        a = self.s.get("portal_alerts", id=alert_id)
        if not a:
            raise PortalError("That alert doesn't exist.", 404)
        # a request the save already cleared can still get its "your changes are ready" email
        if a["status"] != "open" and not (action == "updated" and a.get("action") == "saved"):
            return {"already": True, "status": a["status"], "kind": a["kind"]}
        club = self.s.get("portal_clubs", id=a["club_id"]) if a.get("club_id") else None
        m = self.s.get("portal_members", id=a["member_id"]) if a.get("member_id") else None
        kind = a["kind"]
        if action not in ("approve", "decline", "dismiss", "remove", "updated"):
            raise PortalError("Unknown action.")
        if kind == "new_club" and action in ("approve", "decline"):
            upd = {"status": "approved" if action == "approve" else "declined",
                   "approved_at": iso() if action == "approve" else None}
            match = (a.get("payload") or {}).get("directoryMatch") or {}
            if action == "approve" and not club.get("directory_company") and match.get("company"):
                upd["directory_company"] = match["company"]
            if action == "approve" and not club.get("studio_name"):
                upd["studio_name"] = club["name"]
            self.s.update("portal_clubs", club["id"], upd)
            waiting = [r for r in self.s.find("portal_members", club_id=club["id"]) if r["status"] in ("active", "pending")]
            for r in waiting:
                if action == "approve":
                    self.s.update("portal_members", r["id"], {"status": "active"})
                    self._welcome(r, club)
                else:
                    self.s.update("portal_members", r["id"], {"club_id": None, "status": "new"})
            for other in self.s.find("portal_alerts", club_id=club["id"], status="open"):
                if other["id"] != a["id"] and other["kind"] == "join_request":
                    self.s.update("portal_alerts", other["id"], {"status": "done", "action": action, "decided_at": iso()})
        elif kind in ("outside_invite", "join_request") and action in ("approve", "decline"):
            if action == "approve":
                live = bool(m.get("last_login_at")) and kind == "join_request" or bool(m.get("first_name"))
                self.s.update("portal_members", m["id"], {"status": "active" if live else "invited"})
                if live:
                    self._welcome(m, club)
                else:
                    inviter = self.s.get("portal_members", id=m.get("invited_by")) if m.get("invited_by") else None
                    self._send_invite(m, club, (inviter or {}).get("first_name") or "Your club")
            else:
                if kind == "join_request":
                    self.s.update("portal_members", m["id"], {"club_id": None, "status": "new"})
                else:
                    self._remove_member(m, by=by)
        elif action == "remove" and m:
            self._remove_member(m, by=by)
        elif action == "updated" and club:   # Justin made their changes and saved: tell the club the new version is ready
            dn = (a.get("payload") or {}).get("designNo") or ""
            self._changes_ready(club, dn)
            self.s.insert("portal_alerts", {"kind": "design_emailed", "club_id": club["id"], "member_id": None, "status": "done",
                                            "payload": {"designNo": dn, "kind": "changes", "to": []}})   # for the design's history
        self.s.update("portal_alerts", a["id"], {"status": "done", "action": action, "decided_at": iso()})
        return {"ok": True, "kind": kind, "action": action,
                "club": club["name"] if club else "", "member": (m or {}).get("email", "")}

    def decide_from_link(self, token) -> dict:
        try:
            data = self.link_ser.loads(token, max_age=DECISION_LINK_DAYS * 86400)
        except (BadSignature, SignatureExpired):
            raise PortalError("This link has expired. Open the portal inbox instead.", 400)
        return self.decide(data["a"], data["x"], by="justin-email")

    def design_saved(self, design_no) -> int:
        """Justin saved a new version of a design: its change requests are handled, so they leave the Inbox."""
        n = 0
        for a in self.s.find("portal_alerts", status="open"):
            if a["kind"] == "design_changes" and str((a.get("payload") or {}).get("designNo") or "") == str(design_no):
                self.s.update("portal_alerts", a["id"], {"status": "done", "action": "saved", "decided_at": iso()})
                n += 1
        return n

    def _club_people(self, club):
        """Everyone with a login on the club who could get an email (not JR & Co. test logins)."""
        return [r for r in self.s.find("portal_members", club_id=club["id"])
                if r["status"] in ("active", "invited") and not str(r.get("email") or "").startswith("jrco-test+")]

    def club_for_studio(self, name):
        name = clean(name, 120)
        for c in self.s.find("portal_clubs"):
            if name and c["status"] == "approved" and self._is_club(tuple(self._studio_names(c)), name):
                return c
        return None

    def design_recipients(self, club_name, alert_id=None) -> dict:
        """Who 'Save and email' would write to, with the one or two most likely ticked: whoever sent the request,
        or else whoever was in the portal last."""
        club = self.club_for_studio(club_name)
        if not club:
            return {"club": None, "people": []}
        people = self._club_people(club)
        pick = set()
        a = self.s.get("portal_alerts", id=alert_id) if alert_id else None
        if a and a.get("member_id") and any(r["id"] == a["member_id"] for r in people):
            pick.add(a["member_id"])
        if not pick and people:
            # whoever was in the portal last; if nobody has been, whoever was added most recently (the current contact)
            seen = lambda r: (r.get("last_seen_at") or r.get("last_login_at") or "", r.get("created_at") or "")
            pick.add(max(people, key=seen)["id"])
        return {"club": {"id": club["id"], "name": club["name"]},
                "people": [{"id": r["id"], "email": r["email"], "checked": r["id"] in pick,
                            "name": f"{r.get('first_name') or ''} {r.get('last_name') or ''}".strip(),
                            "signedIn": bool(r.get("last_login_at"))} for r in people]}

    def _rep_cc(self, club) -> str:
        """The club's sales rep's email (Blake for Greenville), or "" when the club has none."""
        if not self.reps or not club:
            return ""
        try:
            return self.reps.email_of(self.reps.club_rep(club)["rep"]) or ""
        except Exception:
            log.exception("[portal] looking up the club's rep failed")
            return ""

    def notify_designs(self, club_id, design_no, kind, member_ids, alert_id=None, sample=False) -> dict:
        """Email the people Justin ticked that their new (or updated) designs are in the portal.
        sample: the same email, from the portal, to Justin only (nothing is closed or sent to the club)."""
        club = self.s.get("portal_clubs", id=club_id)
        if not club:
            raise PortalError("Club not found.", 404)
        design_no = clean(design_no, 20)
        kind = "changes" if kind == "changes" else "new"
        questions = self._open_questions(club, design_no)   # read before this email is logged as sent
        if sample:
            self._designs_email(self.admin_email, kind, design_no, questions=questions)
            return {"sent": [self.admin_email]}
        people = [r for r in self._club_people(club) if r["id"] in set(member_ids or [])]
        if not people:
            raise PortalError("Tick at least one person to email.")
        # the club's sales rep is CC'd (on the first email only, so they get one copy)
        rep_cc = self._rep_cc(club)
        for i, r in enumerate(people):
            self._designs_email(r["email"], kind, design_no, cc=rep_cc if i == 0 else None, questions=questions)
        # for the design's history on the Designs tab ("Emailed Camden the updated designs")
        self.s.insert("portal_alerts", {"kind": "design_emailed", "club_id": club["id"], "member_id": None, "status": "done",
                                        "payload": {"designNo": design_no, "kind": kind,
                                                    "to": [(r.get("first_name") or r["email"]) for r in people]}})
        if kind == "changes":
            a = self.s.get("portal_alerts", id=alert_id) if alert_id else None
            if a and a.get("status") == "open":
                self.s.update("portal_alerts", a["id"], {"status": "done", "action": "updated", "decided_at": iso()})
        return {"sent": [r["email"] for r in people] + ([f"{rep_cc} (CC)"] if rep_cc else [])}

    def _open_questions(self, club, design_no) -> list:
        """Justin's replies on a design (typed in the Studio) since the club was last emailed about it, oldest first,
        as (design name, text). They ride along on the next Save and email so the club sees what he asked."""
        if not club or not design_no:
            return []
        alerts = self.s.find("portal_alerts", club_id=club["id"])
        mine = lambda a: str((a.get("payload") or {}).get("designNo") or "") == str(design_no)
        last = max((a.get("created_at") or "" for a in alerts if a.get("kind") == "design_emailed" and mine(a)), default="")
        replies = sorted((a for a in alerts if a.get("kind") == "design_reply" and mine(a)
                          and (a.get("payload") or {}).get("from") == "jr" and (a.get("created_at") or "") > last),
                         key=lambda a: a.get("created_at") or "")
        if not replies:
            return []
        names = {}
        try:
            d = next((x for x in self._club_sessions(club) if x["number"] == design_no), None)
            if d:
                names = {pg["letter"]: pg["name"] for pg in self._design_pages(club, d)}
        except Exception as e:   # names are a nicety: the questions still go out
            log.warning("portal: design names for %s not loaded: %s", design_no, e)
        out = []
        for a in replies:
            p = a.get("payload") or {}
            L = p.get("letter") or ""
            if not L:
                label = "All your designs"
            else:
                nm = names.get(L) or p.get("design") or ""
                label = f"Design {L}, {nm}" if nm else f"Design {L}"
            out.append((label, p.get("text") or ""))
        return out

    def _designs_email(self, to, kind, design_no, cc=None, questions=None):
        """'Your new designs are ready' or 'Your updated designs are ready'. When Justin replied on a design in the
        Studio (questions), the email quotes each one so the club answers before approving."""
        questions = questions or []
        qs_html = "".join(
            f'<p style="line-height:1.5;margin:0 0 12px;font-size:15px;border-left:3px solid #000000;padding-left:12px">'
            f'<b>{html.escape(lbl)}</b><br>{html.escape(t)}</p>' for lbl, t in questions)
        qs_text = "".join(f"\n{lbl}: {t}" for lbl, t in questions)
        if kind == "changes":
            label = f"design {design_no}" if design_no else "your designs"
            if questions:
                inner = (para(f"We updated {html.escape(label)}, and we have a question before you approve:"
                              if len(questions) == 1 else
                              f"We updated {html.escape(label)}, and we have a few questions before you approve:") +
                         qs_html + para("Answer right under the design in your portal, then approve and pick your quantities.") +
                         button(self.portal_url, "Answer and see your designs"))
                self.signed_mail(to, f"A question on your designs ({design_no})" if design_no else "A question on your designs",
                          "A question on your designs", inner,
                          f"We updated {label}, and we have a question before you approve:{qs_text}\n\n"
                          f"Answer under the design in your portal: {self.portal_url}", cc=cc)
                return
            inner = (para(f"We made the changes you asked for on {html.escape(label)}. Take a look, and when it's right, "
                          "approve it and pick your quantities.") + button(self.portal_url, "See the new version"))
            self.signed_mail(to, f"Your updated designs are ready ({design_no})" if design_no else "Your updated designs are ready",
                      "Your changes are ready", inner,
                      f"We made the changes you asked for on {label}. See the new version: {self.portal_url}", cc=cc)
        else:
            label = f"design {design_no}" if design_no else "new designs"
            inner = (para(f"Your new designs from JR &amp; Co. are ready in your portal ({html.escape(label)}). "
                          "Look through them, tell us what you love or want changed, and pick your quantities.") +
                     (para("We also have a question for you:" if len(questions) == 1 else "We also have a few questions for you:")
                      + qs_html if questions else "") +
                     button(self.portal_url, "Answer and see your designs" if questions else "See your designs"))
            self.signed_mail(to, f"Your new designs are ready ({design_no})" if design_no else "Your new designs are ready",
                      "Your designs are ready", inner,
                      f"Your new designs are ready: {self.portal_url}" + (f"\n\nWe have a question for you:{qs_text}" if questions else ""),
                      cc=cc)

    def _changes_ready(self, club, design_no, people=None):
        """'Your updated designs are ready': to the people given, or everyone at the club."""
        people = self._club_people(club) if people is None else people
        questions = self._open_questions(club, design_no)
        for r in people:
            self._designs_email(r["email"], "changes", design_no, questions=questions)
        return len(people)

    def _welcome(self, m, club):
        inner = (para(f"<b>{html.escape(club['name'])}</b> is set up on the JR &amp; Co. Client Portal. "
                      "Design covers with your logo, approve proofs and track every order in one place.") +
                 button(self.portal_url, "Open the portal"))
        self.signed_mail(m["email"], f"{club['name']} is ready on JR & Co.", "You're all set", inner,
                  f"{club['name']} is set up on the {NAME}: {self.portal_url}")

    def merge_club(self, from_id, into_id) -> dict:
        """A duplicate account (made when the Studio didn't recognise a club's name) folded into the real one: its
        Studio name becomes one of the real account's names, so its designs show there, and it leaves the list.
        Only an account nobody has a login to and no orders under it, so nothing a customer used goes away."""
        a, b = self.s.get("portal_clubs", id=from_id), self.s.get("portal_clubs", id=into_id)
        if not a or not b or a["id"] == b["id"]:
            raise PortalError("Pick two different accounts.", 400)
        if any(m.get("club_id") == a["id"] and m["status"] != "removed" for m in self.s.find("portal_members")):
            raise PortalError(f"{a['name']} has people on it: move or remove them first.", 400)
        if self._club_orders(a) and not self._club_orders(b):
            raise PortalError(f"{a['name']} has orders: check them first.", 400)
        if self._club_sessions(a) and not self._is_club(tuple(self._studio_names(b)), a.get("studio_name") or a["name"]):
            raise PortalError(f"{b['name']} wouldn't pick up designs saved as {a.get('studio_name') or a['name']}. "
                              "Set its Studio name first.", 400)
        self.s.update("portal_clubs", a["id"], {"status": "merged", "merged_into": b["id"]} if "merged_into" in a else {"status": "merged"})
        return self._admin_club(self.s.get("portal_clubs", id=b["id"]))

    def clubs(self) -> list:
        out = []
        members = self.s.find("portal_members")
        for c in sorted(self.s.find("portal_clubs"), key=lambda c: c.get("name") or ""):
            if c.get("status") == "merged":
                continue   # folded into another account: gone from the list (the row stays, so it can be undone)
            people = [self._public_member(m) for m in members
                      if m.get("club_id") == c["id"] and m["status"] != "removed"]
            out.append({**self._admin_club(c), "createdAt": c.get("created_at"), "people": people})
        return out

    def admin_remove(self, member_id) -> None:
        m = self.s.get("portal_members", id=member_id)
        if not m:
            raise PortalError("Not found.", 404)
        self._remove_member(m)

    def sweep_inactive(self) -> int:
        cutoff = now() - _dt.timedelta(days=INACTIVE_DAYS)
        n = 0
        for m in self.s.find("portal_members", status="active"):
            last = parse_iso(m.get("last_seen_at")) or parse_iso(m.get("last_login_at")) or parse_iso(m.get("created_at"))
            if last and last < cutoff and not m.get("inactive_flagged_at"):
                club = self.s.get("portal_clubs", id=m.get("club_id")) if m.get("club_id") else None
                self.s.update("portal_members", m["id"], {"inactive_flagged_at": iso()})
                self._alert("inactive", club, m, {"lastSeen": iso(last)})
                n += 1
        return n


def post_wholesale_form(account: dict) -> bool:
    """Send the account details to the website's wholesale form script (adds the club to the Directory)."""
    fields = {"action": "wholesaleForm", "hp": "", "returnFormat": "json", "format": "json",
              "thankYouUrl": "https://jrcogolf.com/pages/thank-you", "source": "client-portal"}
    for k in ("paymentPreference", "company", "firstName", "lastName", "shipAddr1", "shipAddr2", "shipAddr3",
              "city", "state", "zip", "shipEmail", "shipPhone", "billPhone", "billEmail1", "billEmail2",
              "billEmail3", "billingSame", "billFirst", "billLast", "billAddr1", "billAddr2", "billAddr3",
              "billCity", "billState", "billZip", "fileBase64", "fileName", "fileMime", "notTaxExemptConfirmed"):
        fields[k] = str(account.get(k) or "")
    data = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(WHOLESALE_FORM_URL, data=data, method="POST", headers={
        "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        body = resp.read(4000).decode(errors="replace")
    ok = '"success":true' in body.replace(" ", "")
    (log.info if ok else log.warning)("[portal] wholesale form for %s: %s", account.get("company"), body[:200])
    return ok


# ─── Flask wiring ─────────────────────────────────────────────────────────────

def _decision_page(title, text, ok=True, logo_url=""):
    color = "#000" if ok else "#8b2a1f"
    logo = f'<img src="{html.escape(logo_url)}" alt="JR &amp; Co." style="width:56px;height:auto;display:block">' if logo_url else ""
    return f"""<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title></head><body style="margin:0;background:#ededeb;font-family:Helvetica,Arial,sans-serif">
<div style="background:#000;padding:20px 24px">{logo}</div>
<div style="max-width:440px;margin:48px auto;padding:0 20px"><div style="background:#fff;padding:28px;border:1px solid #d8d8d4">
<h1 style="color:{color};font-size:22px;margin:0 0 10px">{html.escape(title)}</h1>
<p style="line-height:1.5;color:#333;margin:0">{html.escape(text)}</p></div></div></body></html>"""


def register_routes(app, *, supabase, login_required, logger=None, read_directory=None, sync_customer=None,
                    studio=None, read_orders=None, signin_send=None, read_reps=None, rep_commissions=None,
                    set_directory_rep=None, rep_files=None):
    global log
    if logger:
        log = logger
    store = SupabaseStore(supabase) if supabase else MemoryStore()
    if not supabase:
        log.warning("[portal] no Supabase client; portal data will not persist")
    portal_url = (os.environ.get("PORTAL_URL") or "https://jrclientportal.com").strip()
    api_url = (os.environ.get("PORTAL_API_URL") or os.environ.get("BACKEND_URL")
               or "https://machine-scheduler-backend.onrender.com").strip()
    admin_url = (os.environ.get("PORTAL_ADMIN_URL") or "https://machineschedule.netlify.app/portal-admin").strip()
    admin_email = (os.environ.get("PORTAL_ADMIN_EMAIL") or "").strip()
    if not admin_email:
        try:
            import wholesale_signup_notify

            admin_email = wholesale_signup_notify.notify_email()
        except Exception:
            admin_email = ""
    portal = Portal(store, app.secret_key, portal_url, admin_url, api_url, admin_email,
                    read_directory=read_directory, sync_customer=sync_customer, studio=studio,
                    read_orders=read_orders, signin_send=signin_send)
    app.extensions["jrco_portal"] = portal
    import rep_portal
    desk = rep_portal.RepDesk(portal, read_reps=read_reps, commissions=rep_commissions,
                              set_directory_rep=set_directory_rep, files=rep_files,
                              studio_url=(os.environ.get("STUDIO_URL") or "https://machineschedule.netlify.app/headcover-studio"))
    portal.reps = desk
    try:   # a portal picture the Studio just uploaded: straight into this server's cache and the public copy
        import headcover_studio as _hs
        _hs.PICTURE_HOOKS.append(portal.warm_picture)
    except Exception:   # pragma: no cover
        log.exception("[portal] picture hook not set")
    if supabase:   # not in tests: read the sheet and Drive once now, so the first customer after a restart doesn't wait
        threading.Thread(target=portal.warm, daemon=True).start()
    bp = Blueprint("portal", __name__)
    db_lock = threading.Lock()

    def ok(payload=None, status=200):
        return jsonify({"ok": True, **(payload or {})}), status

    def handle(fn):
        def wrapper(*a, **kw):
            try:
                with db_lock:
                    return fn(*a, **kw)
            except PortalError as e:
                return jsonify({"ok": False, "error": str(e)}), e.status
            except Exception:
                log.exception("[portal] %s failed", request.path)
                return jsonify({"ok": False, "error": "Something went wrong. Try again in a minute."}), 500
        wrapper.__name__ = fn.__name__
        return wrapper

    def current_member():
        auth = (request.headers.get("Authorization") or "").strip()
        if not auth.lower().startswith("portal "):
            raise PortalError("Please sign in again.", 401)
        m = portal.member_from_session(auth[7:].strip())
        if m.get("preview") and request.method not in ("GET", "HEAD", "OPTIONS"):
            raise PortalError("This is a preview, so nothing here is saved.", 403)
        return m

    def body():
        return request.get_json(silent=True) or {}

    @bp.route("/api/portal/auth/start", methods=["POST"])
    @handle
    def auth_start():
        portal.start_signin(body().get("email"))
        return ok()

    @bp.route("/api/portal/auth/verify", methods=["POST"])
    @handle
    def auth_verify():
        b = body()
        return ok(portal.verify(token=str(b.get("token") or ""), email=b.get("email"), code=b.get("code")))

    @bp.route("/api/portal/me", methods=["GET"])
    @handle
    def me():
        return ok({"me": portal.me(current_member())})

    @bp.route("/api/portal/profile", methods=["POST"])
    @handle
    def profile():
        return ok({"me": portal.save_profile(current_member(), body())})

    @bp.route("/api/portal/club/claim", methods=["POST"])
    @handle
    def club_claim():
        return ok({"me": portal.claim_club(current_member(), body())})

    @bp.route("/api/portal/club/update", methods=["POST"])
    @handle
    def club_update():
        return ok({"me": portal.update_club(current_member(), body())})

    @bp.route("/api/portal/club/logo", methods=["POST"])
    @handle
    def club_logo():
        return ok({"me": portal.add_logo(current_member(), body())})

    @bp.route("/api/portal/club/logo/primary", methods=["POST"])
    @handle
    def club_logo_primary():
        return ok({"me": portal.set_primary_logo(current_member(), body().get("logoId"))})

    @bp.route("/api/portal/logo/<club_id>/<logo_id>", methods=["GET"])
    def logo_image(club_id, logo_id):
        try:
            with db_lock:
                content, mime = portal.logo_file(club_id, logo_id, request.args.get("t", ""))
        except PortalError as e:
            return Response(str(e), status=e.status)
        resp = Response(content, mimetype=mime)
        resp.headers["Cache-Control"] = "private, max-age=3600"
        return resp

    @bp.route("/api/portal/designs", methods=["GET"])
    @handle
    def designs():
        return ok({"designs": portal.designs(current_member())})

    @bp.route("/api/portal/qr/<token>", methods=["GET"])
    @handle
    def qr_view(token):
        return ok(portal.qr_view(token))

    @bp.route("/api/portal/qr/<token>/start", methods=["POST"])
    @handle
    def qr_start(token):
        return ok(portal.qr_start(token, body()))

    @bp.route("/api/portal/qr/<token>/join", methods=["POST"])
    @handle
    def qr_join(token):
        return ok(portal.qr_join(current_member(), token))

    @bp.route("/api/portal/designs/<number>/opened", methods=["POST"])
    @handle
    def design_opened(number):
        portal.design_opened(current_member(), number)
        return ok()

    @bp.route("/api/portal/admin/club/<club_id>/designs", methods=["GET"])
    @login_required
    @handle
    def admin_club_designs(club_id):
        return ok(portal.admin_club_designs(club_id))

    @bp.route("/api/portal/admin/club/min-qty", methods=["POST"])
    @login_required
    @handle
    def admin_club_min_qty():
        b = body()
        return ok({"club": portal.set_min_qty(b.get("clubId"), b.get("minQty"))})

    @bp.route("/api/portal/club/account", methods=["POST"])
    @handle
    def club_account():
        return ok({"me": portal.order_account(current_member(), body().get("account"))})

    @bp.route("/api/portal/admin/club/from-studio", methods=["POST"])
    @login_required
    @handle
    def admin_club_from_studio():
        c = portal.studio_company_sent(body().get("name"))
        if not c:
            raise PortalError("Add the company name.")
        return ok({"club": portal._admin_club(c)})

    @bp.route("/api/portal/admin/club/person", methods=["POST"])
    @login_required
    @handle
    def admin_club_person():
        b = body()
        return ok({"club": portal.admin_add_person(b.get("clubId"), b.get("firstName"), b.get("lastName"), b.get("email"))})

    @bp.route("/api/portal/admin/open-designs", methods=["GET"])
    @login_required
    @handle
    def admin_open_designs():
        return ok(portal.admin_open_designs())

    @bp.route("/api/portal/admin/design/<number>/hide", methods=["POST", "DELETE"])
    @login_required
    @handle
    def admin_hide_design(number):
        """POST: take a design off the Designs tab; DELETE: put it back."""
        return ok(portal.hide_design(number, request.method == "POST"))

    @bp.route("/api/portal/admin/stale-pictures", methods=["GET"])
    @login_required
    @handle
    def admin_stale_pictures():
        return ok({"designs": portal.stale_pictures(request.args.get("ver", ""))})

    @bp.route("/api/portal/updating.jpg", methods=["GET"])
    def updating_picture():
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "portal-updating.jpg")
        with open(path, "rb") as fh:
            resp = Response(fh.read(), mimetype="image/jpeg")
        resp.headers["Cache-Control"] = "public, max-age=3600"
        return resp

    @bp.route("/api/portal/admin-thumb/<fid>", methods=["GET"])
    def admin_thumb(fid):
        try:
            content = portal.admin_thumb(fid, request.args.get("t", ""))
        except PortalError as e:
            return Response(str(e), status=e.status)
        except Exception:
            log.exception("[portal] admin thumb failed")
            return Response("Please try again in a minute.", status=503)
        resp = Response(content, mimetype="image/jpeg")
        resp.headers["Cache-Control"] = "private, max-age=86400"
        return resp

    @bp.route("/api/portal/designs/<number>/review", methods=["POST"])
    @handle
    def design_review(number):
        b = body()
        return ok({"designs": portal.review_design(current_member(), number, b.get("action"), b.get("note"),
                                                    b.get("items"), b.get("neededBy"), b.get("reason"), b.get("maybes"))})

    @bp.route("/api/portal/design-file/<club_id>/<number>/<kind>", methods=["GET"])
    def design_file(club_id, number, kind):
        try:
            content, mime, club = portal.design_file(club_id, number, kind, request.args.get("t", ""))
        except PortalError as e:
            return Response(str(e), status=e.status)
        except Exception:
            log.exception("[portal] design file failed")
            return Response("Please try again in a minute.", status=503)
        resp = Response(content, mimetype=mime)
        resp.headers["Cache-Control"] = "private, max-age=300" if kind == "proof" else "private, max-age=86400"
        if kind == "proof":
            safe = re.sub(r"[^A-Za-z0-9 ]+", "", club.get("name") or "JR Co") or "JR Co"
            resp.headers["Content-Disposition"] = f'inline; filename="{safe} {number} proofs.pdf"'
        return resp

    @bp.route("/api/portal/orders", methods=["GET"])
    @handle
    def orders():
        return ok(portal.orders(current_member()))

    @bp.route("/api/portal/orders/<number>/reorder", methods=["POST"])
    @handle
    def reorder(number):
        b = body()
        return ok(portal.reorder(current_member(), number, b.get("quantity"), b.get("note")))

    @bp.route("/api/portal/order-image/<club_id>/<number>", methods=["GET"])
    def order_image(club_id, number):
        try:
            content, mime = portal.order_image(club_id, number, request.args.get("t", ""))
        except PortalError as e:
            return Response(str(e), status=e.status)
        except Exception:
            log.exception("[portal] order image failed")
            return Response("Please try again in a minute.", status=503)
        resp = Response(content, mimetype=mime)
        resp.headers["Cache-Control"] = "private, max-age=86400"
        return resp

    @bp.route("/api/portal/admin/design-recipients", methods=["GET"])
    @login_required
    @handle
    def admin_design_recipients():
        return ok(portal.design_recipients(request.args.get("club", ""), request.args.get("alert") or None))

    @bp.route("/api/portal/admin/club/<club_id>/design/<number>/pages", methods=["GET", "POST"])
    @login_required
    @handle
    def admin_design_pages(club_id, number):
        if request.method == "POST":
            return ok(portal.set_design_order(club_id, number, body().get("letters")))
        return ok(portal.admin_design_pages(club_id, number))

    @bp.route("/api/portal/admin/club/<club_id>/design/<number>/any-qty", methods=["POST"])
    @login_required
    @handle
    def admin_design_any_qty(club_id, number):
        return ok(portal.set_any_qty(club_id, number, body().get("letters")))

    @bp.route("/api/portal/designs/<number>/reply", methods=["POST"])
    @handle
    def design_reply(number):
        b = body()
        return ok(portal.reply_design(current_member(), number, b.get("letter"), b.get("text")))

    @bp.route("/api/portal/admin/club/<club_id>/design/<number>/reply", methods=["POST"])
    @login_required
    @handle
    def admin_design_reply(club_id, number):
        b = body()
        return ok(portal.admin_reply_design(club_id, number, b.get("letter"), b.get("text")))

    @bp.route("/api/portal/admin/club/<club_id>/design/<number>/thread", methods=["GET"])
    @login_required
    @handle
    def admin_design_thread_get(club_id, number):
        return ok(portal.admin_design_thread(club_id, number))

    @bp.route("/api/portal/admin/club/<club_id>/design/<number>/shape", methods=["POST"])
    @login_required
    @handle
    def admin_design_shape(club_id, number):
        return ok(portal.set_shape(club_id, number, body().get("letters")))

    @bp.route("/api/portal/admin/reminder-draft", methods=["GET"])
    @login_required
    @handle
    def admin_reminder_draft():
        return ok(portal.reminder_draft(request.args.get("clubId"), request.args.get("designNo"), request.args.get("kind")))

    @bp.route("/api/portal/admin/send-reminder", methods=["POST"])
    @login_required
    @handle
    def admin_send_reminder():
        b = body()
        return ok(portal.send_reminder(b.get("clubId"), b.get("designNo"), b.get("kind"), b.get("memberIds"),
                                       b.get("subject"), b.get("body"), sample=bool(b.get("sample"))))

    @bp.route("/api/portal/admin/notify-designs", methods=["POST"])
    @login_required
    @handle
    def admin_notify_designs():
        b = body()
        return ok(portal.notify_designs(b.get("clubId"), b.get("designNo"), b.get("kind"), b.get("memberIds"), b.get("alertId"),
                                        sample=bool(b.get("sample"))))

    @bp.route("/api/portal/admin/club/<club_id>/test", methods=["POST"])
    @login_required
    @handle
    def admin_club_test(club_id):
        return ok({"url": portal.test_link(club_id)})

    @bp.route("/api/portal/admin/day-link", methods=["POST"])
    @login_required
    @handle
    def admin_day_link():
        b = body()
        return ok(portal.day_link(b.get("email"), b.get("hours") or 24))

    @bp.route("/api/portal/admin/rep-preview", methods=["POST"])
    @login_required
    @handle
    def admin_rep_preview():
        return ok({"url": portal.rep_preview_link(body().get("name"))})

    @bp.route("/api/portal/admin/club/<club_id>/preview", methods=["POST"])
    @login_required
    @handle
    def admin_club_preview(club_id):
        return ok({"url": portal.preview_link(club_id)})

    @bp.route("/api/portal/admin/order-flats", methods=["GET"])
    @login_required
    @handle
    def admin_order_flats():
        return ok({"orders": portal.admin_order_flats(request.args.get("club") or None)})

    @bp.route("/api/portal/admin/club/<club_id>/orders", methods=["GET"])
    @login_required
    @handle
    def admin_club_orders(club_id):
        return ok(portal.admin_club_orders(club_id))

    @bp.route("/api/portal/admin/import/candidates", methods=["GET"])
    @login_required
    @handle
    def admin_import_candidates():
        return ok({"customers": portal.import_candidates()})

    @bp.route("/api/portal/admin/import", methods=["POST"])
    @login_required
    @handle
    def admin_import():
        return ok(portal.import_customers(body().get("companies") or []))

    @bp.route("/api/portal/admin/club/show-flats", methods=["POST"])
    @login_required
    @handle
    def admin_show_flats():
        b = body()
        return ok({"club": portal.set_show_flats(b.get("clubId"), b.get("on"))})

    @bp.route("/api/portal/admin/club/merge", methods=["POST"])
    @login_required
    @handle
    def admin_club_merge():
        b = body()
        return ok({"club": portal.merge_club(b.get("fromId"), b.get("intoId"))})

    @bp.route("/api/portal/admin/club/studio-name", methods=["POST"])
    @login_required
    @handle
    def admin_studio_name():
        b = body()
        return ok({"club": portal.set_studio_name(b.get("clubId"), b.get("name"))})

    @bp.route("/api/portal/club/members", methods=["GET"])
    @handle
    def club_members():
        return ok({"members": portal.members(current_member())})

    @bp.route("/api/portal/club/invite", methods=["POST"])
    @handle
    def club_invite():
        return ok(portal.invite(current_member(), body().get("email")))

    @bp.route("/api/portal/club/remove", methods=["POST"])
    @handle
    def club_remove():
        return ok({"members": portal.remove(current_member(), body().get("memberId"))})

    @bp.route("/api/portal/admin/inbox", methods=["GET"])
    @login_required
    @handle
    def admin_inbox():
        return ok({"alerts": portal.inbox(request.args.get("design") or None)})

    @bp.route("/api/portal/admin/approval/<alert_id>", methods=["GET"])
    @login_required
    @handle
    def admin_approval_kit(alert_id):
        return ok(portal.approval_kit(alert_id))

    @bp.route("/api/portal/admin/decide", methods=["POST"])
    @login_required
    @handle
    def admin_decide():
        b = body()
        return ok(portal.decide(b.get("alertId"), b.get("action")))

    @bp.route("/api/portal/admin/clubs", methods=["GET"])
    @login_required
    @handle
    def admin_clubs():
        return ok({"clubs": portal.clubs()})

    @bp.route("/api/portal/admin/member/remove", methods=["POST"])
    @login_required
    @handle
    def admin_member_remove():
        portal.admin_remove(body().get("memberId"))
        return ok()

    @bp.route("/api/portal/admin/sweep", methods=["POST"])
    @login_required
    @handle
    def admin_sweep():
        return ok({"flagged": portal.sweep_inactive()})

    @bp.route("/portal-decide/<token>", methods=["GET"])
    def decide_link(token):
        try:
            with db_lock:
                r = portal.decide_from_link(token)
        except PortalError as e:
            return _decision_page("Link expired", str(e), ok=False, logo_url=portal.logo_url), 400
        except Exception:
            log.exception("[portal] decide link failed")
            return _decision_page("Something went wrong", "Open the portal inbox to finish this.", ok=False,
                                  logo_url=portal.logo_url), 500
        if r.get("already"):
            return _decision_page("Already handled", "This one was already taken care of.", logo_url=portal.logo_url), 200
        words = {"approve": "Approved", "decline": "Declined", "remove": "Removed", "dismiss": "Kept"}
        what = r.get("club") or ""
        if r.get("member") and r["kind"] != "new_club":
            what = f"{r['member']} at {what}"
        return _decision_page(words.get(r["action"], "Done"),
                              f"{what}. They'll get an email if anything changed for them.", logo_url=portal.logo_url), 200

    def handle_unlocked(fn):   # uploads: a big file going up to Drive mustn't hold every other portal request
        def wrapper(*a, **kw):
            try:
                return fn(*a, **kw)
            except PortalError as e:
                return jsonify({"ok": False, "error": str(e)}), e.status
            except Exception:
                log.exception("[portal] %s failed", request.path)
                return jsonify({"ok": False, "error": "Something went wrong. Try again in a minute."}), 500
        wrapper.__name__ = fn.__name__
        return wrapper

    rep_portal.register_routes(bp, desk=desk, portal=portal, current_member=current_member, handle=handle,
                               handle_unlocked=handle_unlocked, ok=ok, body=body, login_required=login_required,
                               request=request, PortalError=PortalError)

    app.register_blueprint(bp)

    def daily_sweep():
        while True:
            time.sleep(6 * 3600)
            try:
                if supabase:
                    with db_lock:
                        portal.sweep_inactive()
            except Exception:
                log.exception("[portal] inactive sweep failed")

    if os.environ.get("PORTAL_SWEEP", "1") not in ("0", "false", "off"):
        threading.Thread(target=daily_sweep, daemon=True, name="portal-sweep").start()
    return portal
