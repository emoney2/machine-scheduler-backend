"""PGA Show badge scanner: read a badge photo, match the person, keep every lead.

Routes (all behind the normal app login):
  POST /api/show-leads/read-badge   photo of a badge -> name, title, company, city, state, badge id
                                    plus the matching contact from the email list (email, customer?)
  POST /api/show-leads/save         save (or update) one lead in the "PGA Show Leads" tab
  GET  /api/show-leads/list         every lead saved so far, newest first
  GET  /api/show-leads/export.csv   all leads as a CSV for follow-up after the show

Badge reading uses the Claude API (ANTHROPIC_API_KEY on Render). Without a key the scanner
still works: it saves the photo and the person's details are typed in by hand.

Contacts to match against come from a private Google Drive file named "PGA Show Contacts"
(CSV: email, first, last, domain, status). Nothing about the client list is in this repository.
"""
from __future__ import annotations

import base64
import csv
import io
import json
import logging
import os
import re
import threading
import time
import uuid
from datetime import datetime

import requests
from flask import Blueprint, Response, jsonify, request

log = logging.getLogger(__name__)

SHEET_TAB = "PGA Show Leads"
CONTACTS_FILE = "PGA Show Contacts"
BUCKET = "portal-logos"
BADGE_PREFIX = "show-badges/"
MODEL = os.environ.get("BADGE_MODEL", "claude-sonnet-5-5")
COLUMNS = [
    "Lead ID", "Scanned", "First", "Last", "Title", "Company", "City", "State", "Badge ID", "Badge Type",
    "Email", "Phone", "Club Domain", "Club Logo", "On Email List", "Customer Status", "Interest",
    "Interested In", "Notes", "Follow Up By", "Scanned By", "Badge Photo", "Updated",
]

PROMPT = """This is a photo of a trade show badge (PGA Show). Read it and reply with only JSON:
{"first": "", "last": "", "title": "", "company": "", "city": "", "state": "", "badge_id": "", "badge_type": "", "confidence": "high|medium|low"}
- company is the club, course or business printed under the title.
- state is the 2 letter abbreviation if printed.
- badge_id is the number printed under the QR code, digits and dashes exactly as printed.
- badge_type is the word on the colored band (ATTENDEE, EXHIBITOR, PGA MEMBER, MEDIA...).
- Leave a field "" if it isn't printed or you can't read it. Never guess a name.
- confidence is low if the badge is blurry, cut off or covered."""


def read_badge_image(image_bytes, mime="image/jpeg", api_key=None, session=None):
    """Ask Claude to read the badge. Returns a dict of fields, or {"error": ...}."""
    api_key = api_key or os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        return {"error": "no_api_key"}
    body = {
        "model": MODEL,
        "max_tokens": 400,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "image", "source": {"type": "base64", "media_type": mime,
                                             "data": base64.b64encode(image_bytes).decode()}},
                {"type": "text", "text": PROMPT},
            ],
        }],
    }
    try:
        r = (session or requests).post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            json=body,
            timeout=45,
        )
    except Exception as exc:
        return {"error": "network", "detail": str(exc)[:200]}
    if r.status_code >= 400:
        return {"error": "api", "status": r.status_code, "detail": r.text[:300]}
    try:
        text = "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text")
        data = json.loads(re.search(r"\{.*\}", text, re.S).group(0))
    except Exception:
        return {"error": "unreadable"}
    out = {k: str(data.get(k) or "").strip() for k in
           ("first", "last", "title", "company", "city", "state", "badge_id", "badge_type", "confidence")}
    out["state"] = out["state"].upper()[:2] if len(out["state"]) <= 3 else out["state"]
    return out


# ─── Matching a badge to the email list ──────────────────────────────────────

def _norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


NICK = {"mike": "michael", "matt": "matthew", "chris": "christopher", "dave": "david", "dan": "daniel",
        "jim": "james", "jimmy": "james", "bob": "robert", "rob": "robert", "bill": "william", "will": "william",
        "tom": "thomas", "tony": "anthony", "joe": "joseph", "nick": "nicholas", "steve": "steven",
        "andy": "andrew", "drew": "andrew", "ben": "benjamin", "sam": "samuel", "zach": "zachary",
        "josh": "joshua", "jon": "jonathan", "jeff": "jeffrey", "greg": "gregory", "pat": "patrick",
        "rick": "richard", "rich": "richard", "ken": "kenneth", "tim": "timothy", "alex": "alexander"}


def _first_key(name):
    n = _norm(name)
    return NICK.get(n, n)


def match_contact(badge, contacts, club_words=None):
    """Best email-list match for a badge: same last name, then first name or club agrees."""
    last = _norm(badge.get("last"))
    if not last:
        return None
    first = _first_key(badge.get("first"))
    company = _norm(badge.get("company"))
    best, best_score = None, 0
    for c in contacts:
        if _norm(c.get("last")) != last:
            continue
        score = 1
        if first and _first_key(c.get("first")) == first:
            score += 3
        dom = _norm((c.get("domain") or "").split(".")[0])
        if company and dom and (dom in company or company in dom or (club_words and dom in club_words)):
            score += 3
        if score > best_score:
            best, best_score = c, score
    # A last name alone isn't enough; it needs the first name or the club to agree.
    return best if best_score >= 4 else None


# ─── Flask routes ─────────────────────────────────────────────────────────────

def register_routes(app, *, login_required, supabase=None, get_drive=None, get_sheets=None,
                    spreadsheet_id=None, logger=None):
    global log
    if logger:
        log = logger
    bp = Blueprint("show_leads", __name__, url_prefix="/api/show-leads")
    lock = threading.Lock()
    contacts_cache = {"at": 0.0, "rows": []}
    memory_rows = []  # used when Sheets isn't configured (tests, local runs)

    # Contacts from Drive, refreshed every 10 minutes.
    def contacts():
        if time.time() - contacts_cache["at"] < 600 and contacts_cache["rows"]:
            return contacts_cache["rows"]
        rows = []
        try:
            if get_drive:
                drive = get_drive()
                hits = drive.files().list(
                    q=f"name = '{CONTACTS_FILE}' and trashed = false", fields="files(id,mimeType)", pageSize=5
                ).execute().get("files", [])
                if hits:
                    f = hits[0]
                    if f["mimeType"] == "application/vnd.google-apps.spreadsheet":
                        data = drive.files().export(fileId=f["id"], mimeType="text/csv").execute()
                    else:
                        data = drive.files().get_media(fileId=f["id"]).execute()
                    text = data.decode("utf-8-sig") if isinstance(data, bytes) else data
                    rows = list(csv.DictReader(io.StringIO(text)))
        except Exception:
            log.exception("[show-leads] couldn't read %s", CONTACTS_FILE)
        if rows:
            contacts_cache.update(at=time.time(), rows=rows)
        return contacts_cache["rows"]

    # The leads tab in the main spreadsheet.
    def sheet():
        return get_sheets().spreadsheets() if get_sheets and spreadsheet_id else None

    def ensure_tab():
        sh = sheet()
        if not sh:
            return
        meta = sh.get(spreadsheetId=spreadsheet_id, fields="sheets(properties(title))").execute()
        titles = {s["properties"]["title"] for s in meta.get("sheets", [])}
        if SHEET_TAB not in titles:
            sh.batchUpdate(spreadsheetId=spreadsheet_id,
                           body={"requests": [{"addSheet": {"properties": {"title": SHEET_TAB}}}]}).execute()
            sh.values().update(spreadsheetId=spreadsheet_id, range=f"'{SHEET_TAB}'!A1",
                               valueInputOption="RAW", body={"values": [COLUMNS]}).execute()

    def read_rows():
        sh = sheet()
        if not sh:
            return [dict(r) for r in memory_rows]
        ensure_tab()
        vals = sh.values().get(spreadsheetId=spreadsheet_id, range=f"'{SHEET_TAB}'!A1:Z5000").execute().get("values", [])
        if not vals:
            return []
        head = vals[0]
        return [dict(zip(head, r + [""] * (len(head) - len(r)))) | {"_row": i + 2} for i, r in enumerate(vals[1:])]

    def write_row(lead):
        values = [str(lead.get(c, "") or "") for c in COLUMNS]
        sh = sheet()
        if not sh:
            for r in memory_rows:
                if r["Lead ID"] == lead["Lead ID"]:
                    r.update(lead)
                    return
            memory_rows.append({c: lead.get(c, "") for c in COLUMNS})
            return
        existing = next((r for r in read_rows() if r.get("Lead ID") == lead["Lead ID"]), None)
        if existing:
            sh.values().update(spreadsheetId=spreadsheet_id, range=f"'{SHEET_TAB}'!A{existing['_row']}",
                               valueInputOption="RAW", body={"values": [values]}).execute()
        else:
            sh.values().append(spreadsheetId=spreadsheet_id, range=f"'{SHEET_TAB}'!A1",
                               valueInputOption="RAW", insertDataOption="INSERT_ROWS",
                               body={"values": [values]}).execute()

    def save_photo(lead_id, data, mime):
        if not supabase or not data:
            return ""
        path = f"{BADGE_PREFIX}{lead_id}.jpg"
        try:
            supabase.storage.from_(BUCKET).upload(path, data, {"content-type": mime, "upsert": "true"})
            return path
        except Exception:
            log.exception("[show-leads] badge photo upload failed")
            return ""

    @bp.route("/read-badge", methods=["POST"])
    @login_required
    def read_badge():
        f = request.files.get("photo")
        if f:
            data, mime = f.read(), f.mimetype or "image/jpeg"
        else:
            body = request.get_json(silent=True) or {}
            raw = body.get("photo") or ""
            data = base64.b64decode(raw.split(",", 1)[-1]) if raw else b""
            mime = "image/jpeg"
        if not data:
            return jsonify(error="photo required"), 400
        lead_id = (request.form.get("lead_id") or (request.get_json(silent=True) or {}).get("lead_id")
                   or uuid.uuid4().hex[:12])
        photo = save_photo(lead_id, data, mime)
        badge = read_badge_image(data, mime)
        if badge.get("error"):
            return jsonify(lead_id=lead_id, photo=photo, badge={}, read_error=badge["error"], contact=None)
        contact = match_contact(badge, contacts())
        return jsonify(lead_id=lead_id, photo=photo, badge=badge, contact=contact)

    @bp.route("/save", methods=["POST"])
    @login_required
    def save():
        b = request.get_json(silent=True) or {}
        lead_id = b.get("lead_id") or uuid.uuid4().hex[:12]
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        lead = {
            "Lead ID": lead_id,
            "Scanned": b.get("scanned") or now,
            "First": b.get("first", ""), "Last": b.get("last", ""), "Title": b.get("title", ""),
            "Company": b.get("company", ""), "City": b.get("city", ""), "State": b.get("state", ""),
            "Badge ID": b.get("badge_id", ""), "Badge Type": b.get("badge_type", ""),
            "Email": b.get("email", ""), "Phone": b.get("phone", ""),
            "Club Domain": b.get("club_domain", ""), "Club Logo": b.get("club_logo", ""),
            "On Email List": "Yes" if b.get("on_list") else "",
            "Customer Status": b.get("customer_status", ""),
            "Interest": b.get("interest", ""), "Interested In": ", ".join(b.get("interested_in") or []),
            "Notes": b.get("notes", ""), "Follow Up By": b.get("follow_up", ""),
            "Scanned By": b.get("scanned_by", ""), "Badge Photo": b.get("photo", ""), "Updated": now,
        }
        with lock:
            try:
                write_row(lead)
            except Exception as exc:
                log.exception("[show-leads] save failed")
                return jsonify(error="Couldn't save to the sheet", detail=str(exc)[:200]), 503
        return jsonify(ok=True, lead_id=lead_id)

    @bp.route("/list")
    @login_required
    def list_leads():
        rows = [{k: v for k, v in r.items() if k != "_row"} for r in read_rows()]
        rows.sort(key=lambda r: r.get("Scanned", ""), reverse=True)
        return jsonify(leads=rows)

    @bp.route("/export.csv")
    @login_required
    def export():
        out = io.StringIO()
        w = csv.DictWriter(out, fieldnames=COLUMNS, extrasaction="ignore")
        w.writeheader()
        for r in read_rows():
            w.writerow(r)
        return Response(out.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": "attachment; filename=pga-show-leads.csv"})

    app.register_blueprint(bp)
    return bp
