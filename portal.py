"""
JR & Co. wholesale portal — phase 1: accounts, sign-in links, sign-up questionnaire, approvals.

One account per club (portal_clubs), as many people under it as the club needs (portal_members).
The club owns its designs and history; people come and go.

Sign-in has no passwords: a person types their email and gets a link (plus a 6-digit code for
devices where tapping a link opens the wrong browser). The portal session is a signed token sent
as `Authorization: Portal <token>` so it never collides with the admin app's Bearer token.

Customer routes (all under /api/portal):
  POST auth/start          {email}                 send the sign-in link + code
  POST auth/verify         {token} | {email, code} -> {session, me}
  GET  me                                          who am I, my club, what's next
  POST profile             questionnaire part 1 (every person)
  GET  clubs?q=            find an approved club to join (names only)
  POST club/create         questionnaire part 2 (first person from a new club) -> Justin approves
  POST club/join           {clubId} ask to join an existing club -> Justin approves
  POST club/update         club profile edits (logo, colors, address...)
  GET  club/members        the club's people
  POST club/invite         {email} invite a coworker (club-domain emails join at once)
  POST club/remove         {memberId} remove someone (director, head pro, GM)

Justin's side (admin login required):
  GET  admin/inbox         open alerts (new clubs, outside invites, joins, moves, inactive)
  POST admin/decide        {alertId, action: approve|decline|dismiss}
  GET  admin/clubs         every club with its people
  POST admin/member/remove {memberId}
  POST admin/sweep         flag people inactive 6+ months (also runs daily on its own)
  GET  /portal-decide/<t>  one-tap approve/decline from the alert email (signed link, no login)

Storage: Supabase tables from portal_schema.sql. Tests use MemoryStore.
"""
from __future__ import annotations

import datetime as _dt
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
import uuid
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from flask import Blueprint, jsonify, request
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

log = logging.getLogger("portal")

SESSION_DAYS = 30
LINK_MINUTES = 20
CODE_TRIES = 5
INACTIVE_DAYS = 182
DECISION_LINK_DAYS = 14

ROLES = ["Director of Golf", "Head Pro", "Assistant Pro", "Merchandiser / Buyer", "GM", "Other"]
MANAGER_ROLES = {"Director of Golf", "Head Pro", "GM"}
CLUB_TYPES = ["Private", "Public / daily fee", "Resort", "Semi-private", "Municipal"]
HOLES = ["9", "18", "27", "36+"]
PRODUCTS = ["Driver", "Fairway", "Hybrid", "Blade", "Mallet", "Barrel", "Alignment Stick", "Zipper Pouch"]
SEASONS = ["Spring open", "Member-guest", "Summer", "Holiday", "Year-round"]
HEARD_FROM = ["Rep", "Another club", "Trade show", "Instagram", "Email", "Search", "Other"]
NOTIFY = ["Text", "Email", "Both"]

# Personal mailboxes never decide which club someone belongs to.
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


def norm_email(v) -> str:
    e = str(v or "").strip().lower()
    return e if EMAIL_RE.match(e) else ""


def email_domain(email: str) -> str:
    return email.rsplit("@", 1)[-1] if "@" in email else ""


def is_club_domain(domain: str) -> bool:
    return bool(domain) and domain not in FREE_DOMAINS


def norm_phone(v) -> str:
    d = re.sub(r"\D", "", str(v or ""))
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    return d if len(d) == 10 else ""


def club_key(name: str) -> str:
    """'Peachtree G.C.' and 'peachtree golf club' -> same key."""
    n = str(name or "").lower().replace("&", " and ")
    n = re.sub(r"\bg\.?\s*c\.?\b", "golf club", n)
    n = re.sub(r"\bc\.?\s*c\.?\b", "country club", n)
    return re.sub(r"[^a-z0-9]+", "", n)


def sha(v: str) -> str:
    return hashlib.sha256(v.encode()).hexdigest()


def pick(value, allowed, multi=False):
    if multi:
        vals = value if isinstance(value, list) else []
        return [v for v in allowed if v in vals]
    return value if value in allowed else ""


def clean(v, n=200) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


# ─── Storage ──────────────────────────────────────────────────────────────────

class MemoryStore:
    """Same calls as SupabaseStore; used by the tests."""

    def __init__(self):
        self.t: dict[str, list[dict]] = {}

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

    def search(self, table, column, text, **eq):
        t = text.lower()
        return [r for r in self.find(table, **eq) if t in str(r.get(column) or "").lower()]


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

    def search(self, table, column, text, **eq):
        q = self.c.table(table).select("*").ilike(column, f"%{text}%")
        for k, v in eq.items():
            q = q.eq(k, v)
        return q.limit(25).execute().data or []


# ─── Email ────────────────────────────────────────────────────────────────────

def smtp_send(to_email: str, subject: str, html_body: str, text_body: str) -> bool:
    host = (os.environ.get("SMTP_HOST") or "").strip()
    user = (os.environ.get("SMTP_USER") or "").strip()
    pw = (os.environ.get("SMTP_PASSWORD") or "").strip()
    port = int(os.environ.get("SMTP_PORT") or "587")
    sender = (os.environ.get("PORTAL_FROM_EMAIL") or os.environ.get("DESIGN_CONFIRMATION_FROM_EMAIL") or user).strip()
    if not (host and user and pw and to_email):
        log.warning("[portal] SMTP not configured; email to %s not sent: %s", to_email, subject)
        return False
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"JR & Co. <{sender}>"
    msg["To"] = to_email
    msg.attach(MIMEText(text_body, "plain"))
    msg.attach(MIMEText(html_body, "html"))
    try:
        with smtplib.SMTP(host, port, timeout=20) as s:
            s.starttls()
            s.login(user, pw)
            s.sendmail(sender, [to_email], msg.as_string())
        return True
    except Exception:
        log.exception("[portal] email to %s failed", to_email)
        return False


def email_shell(title: str, inner: str) -> str:
    return f"""<!doctype html><html><body style="margin:0;background:#f4f2ee;font-family:Arial,sans-serif;color:#1d1d1b">
<div style="max-width:520px;margin:0 auto;padding:28px 20px">
<div style="font-size:13px;letter-spacing:.14em;font-weight:700;color:#6b6457;margin-bottom:18px">JR &amp; CO.</div>
<div style="background:#fff;border-radius:10px;padding:26px 24px;border:1px solid #e4e0d8">
<h1 style="font-size:20px;margin:0 0 14px">{html.escape(title)}</h1>{inner}</div>
<div style="font-size:12px;color:#8a8478;margin-top:16px">JR &amp; Co. wholesale portal</div></div></body></html>"""


def button(href: str, label: str, color="#1d3b2a") -> str:
    return (f'<a href="{html.escape(href)}" style="display:inline-block;background:{color};color:#fff;'
            f'text-decoration:none;padding:12px 22px;border-radius:8px;font-weight:700;margin:6px 8px 6px 0">'
            f"{html.escape(label)}</a>")


# ─── Portal core (no Flask) ───────────────────────────────────────────────────

class PortalError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


class Portal:
    def __init__(self, store, secret: str, portal_url: str, admin_url: str, api_url: str,
                 admin_email: str, send=smtp_send):
        self.s = store
        self.portal_url = portal_url.rstrip("/")
        self.admin_url = admin_url.rstrip("/")
        self.api_url = api_url.rstrip("/")
        self.admin_email = admin_email
        self.send = send
        self.session_ser = URLSafeTimedSerializer(secret, salt="jrco-portal-session")
        self.link_ser = URLSafeTimedSerializer(secret, salt="jrco-portal-decision")
        self._throttle: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    # ── sign-in ──
    def start_signin(self, raw_email: str) -> None:
        email = norm_email(raw_email)
        if not email:
            raise PortalError("Enter a valid email address.")
        with self._lock:
            hits = [t for t in self._throttle.get(email, []) if time.time() - t < 3600]
            if hits and time.time() - hits[-1] < 30:
                raise PortalError("We just sent you a link. Give it a minute, then check spam.", 429)
            if len(hits) >= 6:
                raise PortalError("Too many sign-in emails this hour. Try again later.", 429)
            self._throttle[email] = hits + [time.time()]
        token = secrets.token_urlsafe(32)
        code = f"{secrets.randbelow(1_000_000):06d}"
        self.s.insert("portal_login_codes", {
            "email": email, "token_hash": sha(token), "code_hash": sha(email + ":" + code),
            "expires_at": iso(now() + _dt.timedelta(minutes=LINK_MINUTES)), "tries": 0,
        })
        link = f"{self.portal_url}/verify?t={token}"
        inner = (f'<p style="line-height:1.5">Tap the button to sign in to the JR &amp; Co. portal.</p>'
                 f"{button(link, 'Sign in')}"
                 f'<p style="line-height:1.5;margin-top:18px">Or type this code on the sign-in screen:</p>'
                 f'<p style="font-size:30px;font-weight:700;letter-spacing:.25em;margin:6px 0">{code}</p>'
                 f'<p style="font-size:13px;color:#6b6457">It works for {LINK_MINUTES} minutes. '
                 f"If you didn't ask for this, ignore it.</p>")
        self.send(email, f"Your JR & Co. sign-in code: {code}", email_shell("Sign in", inner),
                  f"Sign in to the JR & Co. portal: {link}\nOr enter code {code}. "
                  f"It works for {LINK_MINUTES} minutes.")

    def verify(self, token: str = "", email: str = "", code: str = "") -> dict:
        row = None
        if token:
            row = self.s.get("portal_login_codes", token_hash=sha(token))
        else:
            email = norm_email(email)
            code = re.sub(r"\D", "", str(code or ""))
            rows = [r for r in self.s.find("portal_login_codes", email=email) if not r.get("used_at")]
            rows.sort(key=lambda r: r.get("created_at") or "")
            if rows:
                row = rows[-1]
                if (row.get("tries") or 0) >= CODE_TRIES:
                    raise PortalError("Too many wrong codes. Ask for a new email.", 429)
                if row["code_hash"] != sha(email + ":" + code):
                    self.s.update("portal_login_codes", row["id"], {"tries": (row.get("tries") or 0) + 1})
                    raise PortalError("That code doesn't match. Check the newest email.")
        if not row or row.get("used_at") or (parse_iso(row["expires_at"]) or now()) < now():
            raise PortalError("That sign-in link has expired or was already used. Ask for a new one.")
        self.s.update("portal_login_codes", row["id"], {"used_at": iso()})
        member = self._member_for_signin(row["email"])
        return {"session": self.session_for(member), "me": self.me(member)}

    def _member_for_signin(self, email: str) -> dict:
        m = self._active_or_latest(email)
        if m:
            if m["status"] == "removed":
                # Someone who left a club and comes back starts fresh (maybe at a new club).
                m = self.s.insert("portal_members", {"email": email, "status": "new", "session_version": 1})
            fields = {"last_login_at": iso()}
            if m["status"] == "invited":
                fields["status"] = "active"
                club = self.s.get("portal_clubs", id=m.get("club_id")) if m.get("club_id") else None
                if club:
                    self._alert("new_member", club, m, {"how": "accepted invite"})
            if m.get("inactive_flagged_at"):
                fields["inactive_flagged_at"] = None
            return self.s.update("portal_members", m["id"], fields) or {**m, **fields}
        m = self.s.insert("portal_members", {"email": email, "status": "new", "session_version": 1,
                                             "last_login_at": iso()})
        # Club email domain -> straight into that club, no forms, no approval.
        club = self._club_for_domain(email_domain(email))
        if club:
            m = self.s.update("portal_members", m["id"], {"club_id": club["id"], "status": "active",
                                                          "joined_via": "domain"}) or m
            self._alert("new_member", club, m, {"how": "club email"})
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
        m = self.s.get("portal_members", id=data.get("m"))
        if not m or m["status"] == "removed" or (m.get("session_version") or 1) != data.get("v"):
            raise PortalError("Please sign in again.", 401)
        last = parse_iso(m.get("last_seen_at"))
        if not last or now() - last > _dt.timedelta(hours=6):
            self.s.update("portal_members", m["id"], {"last_seen_at": iso()})
        return m

    # ── who am I ──
    def me(self, m) -> dict:
        club = self.s.get("portal_clubs", id=m["club_id"]) if m.get("club_id") else None
        if not m.get("first_name") or not m.get("terms_accepted_at"):
            step = "profile"
        elif not club:
            step = "club"
        elif club["status"] != "approved" or m["status"] == "pending":
            step = "pending"
        elif club["status"] == "approved" and m["status"] == "active":
            step = "dashboard"
        else:
            step = "pending"
        return {
            "step": step,
            "member": self._public_member(m),
            "club": self._public_club(club) if club else None,
            "canManage": m.get("role") in MANAGER_ROLES,
            "options": {"roles": ROLES, "clubTypes": CLUB_TYPES, "holes": HOLES, "products": PRODUCTS,
                        "seasons": SEASONS, "heardFrom": HEARD_FROM, "notify": NOTIFY},
        }

    @staticmethod
    def _public_member(m):
        keys = ["id", "email", "first_name", "last_name", "role", "phone", "notify_pref", "status",
                "prev_club", "last_login_at", "created_at"]
        return {k: m.get(k) for k in keys}

    @staticmethod
    def _public_club(c):
        keys = ["id", "name", "status", "club_type", "holes", "ship_to", "logo_url", "colors",
                "interests", "buy_seasons", "heard_from", "ap_email", "email_domain"]
        return {k: c.get(k) for k in keys}

    # ── questionnaire part 1 ──
    def save_profile(self, m, body) -> dict:
        first, last = clean(body.get("firstName"), 60), clean(body.get("lastName"), 60)
        role = pick(body.get("role"), ROLES)
        phone = norm_phone(body.get("phone"))
        notify = pick(body.get("notify"), NOTIFY) or "Email"
        if not first or not last:
            raise PortalError("Add your first and last name.")
        if not role:
            raise PortalError("Pick your role.")
        if not phone:
            raise PortalError("Add a 10-digit mobile number.")
        if not m.get("terms_accepted_at") and not body.get("acceptTerms"):
            raise PortalError("Please accept the terms to continue.")
        prev = clean(body.get("prevClub"), 120)
        fields = {"first_name": first, "last_name": last, "role": role, "phone": phone,
                  "notify_pref": notify, "prev_club": prev}
        if not m.get("terms_accepted_at"):
            fields["terms_accepted_at"] = iso()
        m = self.s.update("portal_members", m["id"], fields) or {**m, **fields}
        self._detect_move(m)
        club = self.s.get("portal_clubs", id=m["club_id"]) if m.get("club_id") else None
        if club:
            self._flush_move(m, club)
        return self.me(self.s.get("portal_members", id=m["id"]) or m)

    def _detect_move(self, m):
        """Same person (email or phone) live at another club, or they named a previous club."""
        if m.get("move_checked"):
            return
        others = []
        for r in self.s.find("portal_members", phone=m.get("phone")) if m.get("phone") else []:
            if r["id"] != m["id"] and r.get("club_id") and r.get("club_id") != m.get("club_id"):
                others.append(r)
        for r in self.s.find("portal_members", email=m["email"]):
            if r["id"] != m["id"] and r.get("club_id") and r.get("club_id") != m.get("club_id"):
                others.append(r)
        from_club = None
        if others:
            others.sort(key=lambda r: r.get("created_at") or "")
            from_club = self.s.get("portal_clubs", id=others[-1]["club_id"])
        elif m.get("prev_club"):
            key = club_key(m["prev_club"])
            from_club = next((c for c in self.s.find("portal_clubs", status="approved")
                              if c.get("name_key") == key), None)
        fields = {"move_checked": True}
        if from_club or m.get("prev_club"):
            fields["move_from"] = from_club["name"] if from_club else m.get("prev_club")
            fields["move_from_club_id"] = from_club["id"] if from_club else None
        self.s.update("portal_members", m["id"], fields)
        m.update(fields)

    # ── clubs ──
    def find_clubs(self, q: str) -> list:
        q = clean(q, 60)
        if len(q) < 2:
            return []
        rows = self.s.search("portal_clubs", "name", q, status="approved")
        return [{"id": c["id"], "name": c["name"]} for c in rows[:12]]

    def create_club(self, m, body) -> dict:
        if m.get("club_id"):
            raise PortalError("You're already on a club account.")
        name = clean(body.get("name"), 120)
        if not name:
            raise PortalError("Add your club's name.")
        ship = body.get("shipTo") or {}
        ship_to = {k: clean(ship.get(k), 120) for k in ("line1", "line2", "city", "state", "zip")}
        if not (ship_to["line1"] and ship_to["city"] and ship_to["state"] and ship_to["zip"]):
            raise PortalError("Add the shipping address.")
        ctype = pick(body.get("clubType"), CLUB_TYPES)
        if not ctype:
            raise PortalError("Pick the club type.")
        key = club_key(name)
        dup = next((c for c in self.s.find("portal_clubs") if c.get("name_key") == key
                    and c["status"] in ("approved", "pending")), None)
        if dup and dup["status"] == "approved":
            return self.join_club(m, dup["id"])
        if dup:
            raise PortalError("That club is already waiting for approval. We'll email you as soon as it's set up.")
        domain = email_domain(m["email"])
        colors = [c for c in (body.get("colors") or []) if re.fullmatch(r"#[0-9a-fA-F]{6}", str(c))][:3]
        club = self.s.insert("portal_clubs", {
            "name": name, "name_key": key, "status": "pending",
            "email_domain": domain if is_club_domain(domain) else None,
            "club_type": ctype, "holes": pick(body.get("holes"), HOLES), "ship_to": ship_to,
            "logo_url": clean(body.get("logoUrl"), 500) or None, "colors": colors,
            "interests": pick(body.get("interests"), PRODUCTS, True),
            "buy_seasons": pick(body.get("buySeasons"), SEASONS, True),
            "heard_from": pick(body.get("heardFrom"), HEARD_FROM),
            "ap_email": norm_email(body.get("apEmail")) or None,
            "created_by": m["id"],
        })
        m = self.s.update("portal_members", m["id"], {"club_id": club["id"], "status": "active",
                                                      "joined_via": "founder"}) or m
        self._alert("new_club", club, m, {})
        self._flush_move(m, club)
        return self.me(m)

    def join_club(self, m, club_id) -> dict:
        club = self.s.get("portal_clubs", id=club_id)
        if not club or club["status"] != "approved":
            raise PortalError("We couldn't find that club.", 404)
        if m.get("club_id") == club["id"]:
            return self.me(m)
        if m.get("club_id"):
            raise PortalError("You're already on a club account.")
        auto = club.get("email_domain") and email_domain(m["email"]) == club["email_domain"]
        status = "active" if auto else "pending"
        m = self.s.update("portal_members", m["id"], {"club_id": club["id"], "status": status,
                                                      "joined_via": "domain" if auto else "request"}) or m
        self._alert("new_member" if auto else "join_request", club, m, {"how": "asked to join"})
        self._flush_move(m, club)
        return self.me(m)

    def _flush_move(self, m, to_club):
        """Once a person who came from another club lands on a club, tell Justin once."""
        m = self.s.get("portal_members", id=m["id"]) or m
        if not m.get("move_from") or m.get("move_alerted"):
            return
        if m.get("move_from_club_id") == to_club["id"] or club_key(m["move_from"]) == to_club.get("name_key"):
            return
        self.s.update("portal_members", m["id"], {"move_alerted": True})
        self._alert("moved", to_club, m, {"fromClub": m["move_from"], "fromClubId": m.get("move_from_club_id")})

    def update_club(self, m, body) -> dict:
        club = self._my_club(m)
        fields = {}
        if "logoUrl" in body:
            fields["logo_url"] = clean(body.get("logoUrl"), 500) or None
        if "colors" in body:
            fields["colors"] = [c for c in (body.get("colors") or []) if re.fullmatch(r"#[0-9a-fA-F]{6}", str(c))][:3]
        if "shipTo" in body:
            ship = body.get("shipTo") or {}
            fields["ship_to"] = {k: clean(ship.get(k), 120) for k in ("line1", "line2", "city", "state", "zip")}
        if "apEmail" in body:
            fields["ap_email"] = norm_email(body.get("apEmail")) or None
        for k, col, allowed in (("interests", "interests", PRODUCTS), ("buySeasons", "buy_seasons", SEASONS)):
            if k in body:
                fields[col] = pick(body.get(k), allowed, True)
        if fields:
            self.s.update("portal_clubs", club["id"], fields)
        return self.me(m)

    def _my_club(self, m):
        club = self.s.get("portal_clubs", id=m.get("club_id")) if m.get("club_id") else None
        if not club or club["status"] != "approved" or m["status"] != "active":
            raise PortalError("Your club account isn't active yet.", 403)
        return club

    # ── team ──
    def members(self, m) -> list:
        club = self._my_club(m)
        rows = [r for r in self.s.find("portal_members", club_id=club["id"]) if r["status"] != "removed"]
        rows.sort(key=lambda r: (r["status"] != "active", r.get("first_name") or r["email"]))
        return [self._public_member(r) for r in rows]

    def invite(self, m, raw_email) -> dict:
        club = self._my_club(m)
        email = norm_email(raw_email)
        if not email:
            raise PortalError("Enter a valid email address.")
        existing = self._active_or_latest(email)
        if existing and existing["status"] != "removed" and existing.get("club_id") == club["id"]:
            raise PortalError("They're already on your account.")
        if existing and existing["status"] in ("active", "pending") and existing.get("club_id"):
            raise PortalError("That email is already on another club's account. Ask them to contact us.")
        same_domain = club.get("email_domain") and email_domain(email) == club["email_domain"]
        status = "invited" if same_domain else "pending"
        fields = {"club_id": club["id"], "status": status, "invited_by": m["id"],
                  "joined_via": "invite"}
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
        inner = (f'<p style="line-height:1.5">{html.escape(inviter)} added you to '
                 f"<b>{html.escape(club['name'])}</b>'s JR &amp; Co. account. Design, approve and track "
                 f"your club's headcovers any time.</p>{button(link, 'Open the portal')}"
                 f'<p style="font-size:13px;color:#6b6457">Sign in with this email address: '
                 f"{html.escape(member['email'])}</p>")
        self.send(member["email"], f"You've been added to {club['name']} on JR & Co.",
                  email_shell("You're in", inner),
                  f"{inviter} added you to {club['name']}'s JR & Co. account. Sign in at {link} "
                  f"with {member['email']}.")

    def remove(self, m, member_id) -> list:
        club = self._my_club(m)
        if m.get("role") not in MANAGER_ROLES and member_id != m["id"]:
            raise PortalError("Only the director, head pro or GM can remove people.", 403)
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
        who = f"{(m or {}).get('first_name') or ''} {(m or {}).get('last_name') or ''}".strip() or (m or {}).get("email", "")
        role = (m or {}).get("role") or ""
        cname = (club or {}).get("name", "")
        kind = alert["kind"]
        p = alert.get("payload") or {}
        buttons = ""
        if kind == "new_club":
            subj, line = f"New club wants in: {cname}", f"{who} ({role or 'role not set'}, {m['email']}) signed up {cname}."
            ship = club.get("ship_to") or {}
            line += f"<br>{html.escape(club.get('club_type') or '')} · {html.escape(ship.get('city', ''))}, {html.escape(ship.get('state', ''))}"
            buttons = button(self.decision_link(alert["id"], "approve"), "Approve club") + \
                button(self.decision_link(alert["id"], "decline"), "Decline", "#8b2a1f")
        elif kind in ("outside_invite", "join_request"):
            how = f"invited by {p.get('invitedBy')}" if kind == "outside_invite" else "asked to join"
            subj, line = f"Approve {m['email']} for {cname}?", f"{who or m['email']} was {how}. Their email isn't a club address."
            buttons = button(self.decision_link(alert["id"], "approve"), "Let them in") + \
                button(self.decision_link(alert["id"], "decline"), "Decline", "#8b2a1f")
        elif kind == "moved":
            subj = f"{who or m['email']} moved to {cname}"
            line = f"{who} moved from {p.get('fromClub') or 'another club'} to {cname}. Welcome them, and {p.get('fromClub') or 'their old club'} has someone new to win over."
        elif kind == "new_member":
            subj, line = f"New person at {cname}: {who or m['email']}", f"{who or m['email']} joined {cname} ({p.get('how')})."
            buttons = button(self.decision_link(alert["id"], "remove"), "That's not right, remove them", "#8b2a1f")
        elif kind == "inactive":
            subj = f"{who or m['email']} at {cname} hasn't signed in for 6 months"
            line = "Keep them, or remove their access."
            buttons = button(self.decision_link(alert["id"], "dismiss"), "Keep") + \
                button(self.decision_link(alert["id"], "remove"), "Remove", "#8b2a1f")
        else:
            return
        inner = f'<p style="line-height:1.5">{line}</p>{buttons}<p style="margin-top:16px">{button(self.admin_url, "Open the portal inbox", "#6b6457")}</p>'
        self.send(self.admin_email, subj, email_shell(subj, inner), re.sub("<[^>]+>", " ", line) + f"\n{self.admin_url}")

    def inbox(self) -> list:
        alerts = self.s.find("portal_alerts", status="open")
        alerts.sort(key=lambda a: a.get("created_at") or "", reverse=True)
        out = []
        clubs = {c["id"]: c for c in self.s.find("portal_clubs")}
        for a in alerts:
            m = self.s.get("portal_members", id=a["member_id"]) if a.get("member_id") else None
            c = clubs.get(a.get("club_id"))
            out.append({"id": a["id"], "kind": a["kind"], "createdAt": a.get("created_at"),
                        "payload": a.get("payload") or {},
                        "club": self._public_club(c) if c else None,
                        "member": self._public_member(m) if m else None})
        return out

    def decide(self, alert_id, action, by="justin") -> dict:
        a = self.s.get("portal_alerts", id=alert_id)
        if not a:
            raise PortalError("That alert doesn't exist.", 404)
        if a["status"] != "open":
            return {"already": True, "status": a["status"], "kind": a["kind"]}
        club = self.s.get("portal_clubs", id=a["club_id"]) if a.get("club_id") else None
        m = self.s.get("portal_members", id=a["member_id"]) if a.get("member_id") else None
        kind = a["kind"]
        if action not in ("approve", "decline", "dismiss", "remove"):
            raise PortalError("Unknown action.")
        if kind == "new_club" and action in ("approve", "decline"):
            self.s.update("portal_clubs", club["id"], {"status": "approved" if action == "approve" else "declined",
                                                       "approved_at": iso() if action == "approve" else None})
            if action == "approve" and m:
                self._welcome(m, club)
            if action == "decline" and m:
                self.s.update("portal_members", m["id"], {"club_id": None, "status": "new"})
        elif kind in ("outside_invite", "join_request") and action in ("approve", "decline"):
            if action == "approve":
                self.s.update("portal_members", m["id"], {"status": "active" if m.get("last_login_at") else "invited"})
                if m.get("last_login_at"):
                    self._welcome(m, club)
                else:
                    inviter = self.s.get("portal_members", id=m.get("invited_by")) if m.get("invited_by") else None
                    self._send_invite(m, club, (inviter or {}).get("first_name") or "Your club")
            else:
                self.s.update("portal_members", m["id"], {"status": "removed", "removed_at": iso(), "removed_by": by,
                                                          "session_version": (m.get("session_version") or 1) + 1})
        elif action == "remove" and m:
            self._remove_member(m, by=by)
        self.s.update("portal_alerts", a["id"], {"status": "done", "action": action, "decided_at": iso()})
        return {"ok": True, "kind": kind, "action": action,
                "club": club["name"] if club else "", "member": (m or {}).get("email", "")}

    def decide_from_link(self, token) -> dict:
        try:
            data = self.link_ser.loads(token, max_age=DECISION_LINK_DAYS * 86400)
        except (BadSignature, SignatureExpired):
            raise PortalError("This link has expired. Open the portal inbox instead.", 400)
        return self.decide(data["a"], data["x"], by="justin-email")

    def _welcome(self, m, club):
        inner = (f'<p style="line-height:1.5"><b>{html.escape(club["name"])}</b> is set up on the JR &amp; Co. '
                 f"portal. Design covers with your logo, approve proofs, and track every order in one place.</p>"
                 f"{button(self.portal_url, 'Open the portal')}")
        self.send(m["email"], f"{club['name']} is ready on JR & Co.", email_shell("You're all set", inner),
                  f"{club['name']} is set up on the JR & Co. portal: {self.portal_url}")

    def clubs(self) -> list:
        out = []
        members = self.s.find("portal_members")
        for c in sorted(self.s.find("portal_clubs"), key=lambda c: c.get("name") or ""):
            people = [self._public_member(m) for m in members
                      if m.get("club_id") == c["id"] and m["status"] != "removed"]
            out.append({**self._public_club(c), "createdAt": c.get("created_at"), "people": people})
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


# ─── Flask wiring ─────────────────────────────────────────────────────────────

def _decision_page(title, text, ok=True):
    color = "#1d3b2a" if ok else "#8b2a1f"
    return f"""<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title></head><body style="margin:0;background:#f4f2ee;font-family:Arial,sans-serif">
<div style="max-width:440px;margin:60px auto;padding:0 20px"><div style="background:#fff;border-radius:12px;
padding:28px;border:1px solid #e4e0d8"><div style="font-size:12px;letter-spacing:.14em;font-weight:700;color:#6b6457">
JR &amp; CO. PORTAL</div><h1 style="color:{color};font-size:22px">{html.escape(title)}</h1>
<p style="line-height:1.5;color:#333">{html.escape(text)}</p></div></div></body></html>"""


def register_routes(app, *, supabase, login_required, logger=None):
    global log
    if logger:
        log = logger
    store = SupabaseStore(supabase) if supabase else MemoryStore()
    if not supabase:
        log.warning("[portal] no Supabase client; portal data will not persist")
    portal_url = (os.environ.get("PORTAL_URL") or "https://machineschedule.netlify.app/portal").strip()
    api_url = (os.environ.get("PORTAL_API_URL") or os.environ.get("BACKEND_URL")
               or "https://machine-scheduler-backend.onrender.com").strip()
    admin_url = (os.environ.get("PORTAL_ADMIN_URL") or "https://machineschedule.netlify.app/portal-admin").strip()
    admin_email = (os.environ.get("PORTAL_ADMIN_EMAIL") or "").strip()
    if not admin_email:
        try:  # same inbox that already gets wholesale sign-up alerts
            import wholesale_signup_notify

            admin_email = wholesale_signup_notify.notify_email()
        except Exception:
            admin_email = ""
    portal = Portal(store, app.secret_key, portal_url, admin_url, api_url, admin_email)
    app.extensions["jrco_portal"] = portal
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
        return portal.member_from_session(auth[7:].strip())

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

    @bp.route("/api/portal/clubs", methods=["GET"])
    @handle
    def clubs_search():
        current_member()
        return ok({"clubs": portal.find_clubs(request.args.get("q", ""))})

    @bp.route("/api/portal/club/create", methods=["POST"])
    @handle
    def club_create():
        return ok({"me": portal.create_club(current_member(), body())})

    @bp.route("/api/portal/club/join", methods=["POST"])
    @handle
    def club_join():
        return ok({"me": portal.join_club(current_member(), body().get("clubId"))})

    @bp.route("/api/portal/club/update", methods=["POST"])
    @handle
    def club_update():
        return ok({"me": portal.update_club(current_member(), body())})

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

    # Justin's side
    @bp.route("/api/portal/admin/inbox", methods=["GET"])
    @login_required
    @handle
    def admin_inbox():
        return ok({"alerts": portal.inbox()})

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
            return _decision_page("Link expired", str(e), ok=False), 400
        except Exception:
            log.exception("[portal] decide link failed")
            return _decision_page("Something went wrong", "Open the portal inbox to finish this.", ok=False), 500
        if r.get("already"):
            return _decision_page("Already handled", "This one was already taken care of."), 200
        words = {"approve": "Approved", "decline": "Declined", "remove": "Removed", "dismiss": "Kept"}
        what = r.get("club") or ""
        if r.get("member") and r["kind"] != "new_club":
            what = f"{r['member']} at {what}"
        return _decision_page(words.get(r["action"], "Done"), f"{what}. They'll get an email if anything changed for them."), 200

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
