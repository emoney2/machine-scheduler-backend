"""Portal sign in notes sent from the owner's own Gmail.

Club mail filters quietly drop "sign in code" emails from a new address, but they already accept mail
from the owner's own mailbox. The owner connects that mailbox once at /api/portal/admin/gmail/connect,
through the OAUTH_CLIENT_ID app (an Internal app in the company's Google org, so the login doesn't run
out). The login is kept in the private portal bucket and refreshed by the server.
"""
from __future__ import annotations

import base64
import json
import os
from email.mime.text import MIMEText
from email.utils import formataddr, make_msgid
from urllib.parse import urlencode

import requests
from flask import Response, redirect, request
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2.credentials import Credentials
from itsdangerous import URLSafeTimedSerializer

BUCKET = "portal-logos"   # private bucket, read with the service key only
PATH = "_system/portal_gmail_login.json"
SCOPES = ["openid", "https://www.googleapis.com/auth/userinfo.email",
          "https://www.googleapis.com/auth/userinfo.profile", "https://www.googleapis.com/auth/gmail.send"]
TOKEN_URL = "https://oauth2.googleapis.com/token"


def _domain() -> str:
    """The company's mail domain, taken from the portal's own sending address."""
    addr = (os.environ.get("PORTAL_SMTP_USER") or os.environ.get("SMTP_USER") or "").strip().lower()
    return addr.split("@")[-1] if "@" in addr else ""


def _page(title: str, text: str, status: int = 200):
    html = ("<!doctype html><meta name=viewport content='width=device-width,initial-scale=1'>"
            "<body style='font-family:Arial;padding:40px;max-width:480px;margin:auto'>"
            f"<h2>{title}</h2><p>{text}</p></body>")
    return Response(html, status=status, mimetype="text/html")


def setup(app, *, supabase, login_required, logger):
    """Adds the connect routes and returns send(to, subject, text) -> bool."""
    state = {"creds": None, "who": {}}
    ser = URLSafeTimedSerializer(app.secret_key, salt="portal-gmail")

    def redirect_uri():
        base = (os.environ.get("BACKEND_PUBLIC_URL") or "https://machine-scheduler-backend.onrender.com").rstrip("/")
        return f"{base}/api/portal/admin/gmail/callback"

    def creds():
        if state["creds"] is None and supabase:
            try:
                info = json.loads(supabase.storage.from_(BUCKET).download(PATH))
                state["who"] = info.get("who") or {}
                state["creds"] = Credentials.from_authorized_user_info(info)
            except Exception:
                state["creds"] = False   # not connected yet
        c = state["creds"] or None
        if c and not c.valid:
            c.refresh(GoogleRequest())
        return c

    @app.route("/api/portal/admin/gmail/connect", methods=["GET"])
    @login_required
    def portal_gmail_connect():
        q = {"client_id": os.environ.get("OAUTH_CLIENT_ID", ""), "redirect_uri": redirect_uri(),
             "response_type": "code", "scope": " ".join(SCOPES), "access_type": "offline",
             "prompt": "consent", "state": ser.dumps("connect")}
        if _domain():
            q["hd"] = _domain()
        return redirect("https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(q))

    @app.route("/api/portal/admin/gmail/callback", methods=["GET"])
    def portal_gmail_callback():
        try:
            ser.loads(request.args.get("state", ""), max_age=900)
        except Exception:
            return _page("Link expired", "Open the Reconnect Gmail link again.", 400)
        if request.args.get("error") or not request.args.get("code"):
            return _page("Not connected", "Google didn't give permission. Open the link again and tap Allow.", 400)
        cid, secret = os.environ.get("OAUTH_CLIENT_ID", ""), os.environ.get("OAUTH_CLIENT_SECRET", "")
        r = requests.post(TOKEN_URL, timeout=20, data={
            "code": request.args["code"], "client_id": cid, "client_secret": secret,
            "redirect_uri": redirect_uri(), "grant_type": "authorization_code"})
        tok = r.json() if r.ok else {}
        if not tok.get("refresh_token"):
            logger.error("[portal] Gmail connect failed: %s %s", r.status_code, r.text[:300])
            return _page("Not connected", "Google didn't finish the connection. Open the link again.", 400)
        who = {}
        try:   # the id_token came straight from Google over TLS: read its claims
            part = (tok.get("id_token") or "").split(".")[1]
            claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
            who = {"address": claims.get("email", ""), "name": claims.get("name", "")}
        except Exception:
            logger.exception("[portal] could not read the connected Gmail account")
        addr = (who.get("address") or "").lower()
        if not addr or (_domain() and not addr.endswith("@" + _domain())):
            return _page("Wrong account", "Open the link again and pick your company Google account.", 400)
        info = {"token": tok.get("access_token"), "refresh_token": tok["refresh_token"], "client_id": cid,
                "client_secret": secret, "token_uri": TOKEN_URL, "scopes": SCOPES, "who": who}
        supabase.storage.from_(BUCKET).upload(PATH, json.dumps(info).encode(),
                                              {"content-type": "application/json", "upsert": "true"})
        state["creds"] = None
        logger.info("[portal] Gmail connected for sign in notes")
        return _page("Gmail connected", "Portal sign in codes now go out from your own email. You can close this page.")

    def send(to_email: str, subject: str, text: str) -> bool:
        from googleapiclient.discovery import build

        c = creds()
        if not c:
            logger.warning("[portal] Gmail not connected for sign in notes; using the standard email")
            return False
        addr, name = state["who"].get("address", ""), state["who"].get("name", "")
        msg = MIMEText(text, "plain", "utf-8")
        msg["To"] = to_email
        msg["From"] = formataddr((name, addr)) if name else addr
        msg["Subject"] = subject
        msg["Message-ID"] = make_msgid(domain=addr.split("@")[-1] or None)
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode().rstrip("=")
        build("gmail", "v1", credentials=c, cache_discovery=False).users().messages().send(
            userId="me", body={"raw": raw}).execute()
        logger.info("[portal] sign in note sent from the connected Gmail")
        return True

    return send
