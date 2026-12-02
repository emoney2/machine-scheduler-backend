"""
Headcover Studio data (cut-pattern templates, 3D proofs, swatches, fonts) served privately.

These files used to sit in the frontend's public folder, where anyone could download the cut
patterns. They now live in studio_data/ on the backend and are only served behind a key:

  GET /api/headcover-studio/data-key                 (admin login) -> {"base": ".../data/<key>/"}
  GET /api/headcover-studio/data/<key>/<path>        the file, if the key is good

The key is the same all week (so browsers and the Fire tablet keep their cache) and last week's
key still works, so a Studio left open over the weekend change keeps loading. It's an HMAC of the
week, signed with the app's secret key: nobody can make one without logging in.

headcover_tools writes new designs / proofs / swatches straight into studio_data/.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import hmac
import os
import re

from flask import abort, jsonify, request, send_from_directory

STUDIO_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "studio_data")
CACHE_SECONDS = 7 * 24 * 3600


def _week(offset=0) -> str:
    d = _dt.datetime.now(_dt.timezone.utc).date() - _dt.timedelta(weeks=offset)
    y, w, _ = d.isocalendar()
    return f"{y}w{w:02d}"


def make_key(secret: str, week: str | None = None) -> str:
    week = week or _week()
    sig = hmac.new(str(secret).encode(), f"studio-data:{week}".encode(), hashlib.sha256).hexdigest()[:32]
    return f"{week}.{sig}"


def key_ok(secret: str, key: str) -> bool:
    week = str(key or "").split(".", 1)[0]
    if week not in (_week(0), _week(1)):
        return False
    return hmac.compare_digest(make_key(secret, week), str(key))


_VER = {}


def data_version() -> str:
    """A short hash of everything in studio_data: changes whenever a pattern, proof or swatch changes."""
    if "v" not in _VER:
        h = hashlib.sha1()
        for root, dirs, files in sorted(os.walk(STUDIO_DATA_DIR)):
            dirs.sort()
            for f in sorted(files):
                path = os.path.join(root, f)
                h.update(os.path.relpath(path, STUDIO_DATA_DIR).encode())
                with open(path, "rb") as fh:
                    h.update(fh.read())
        _VER["v"] = h.hexdigest()[:10]
    return _VER["v"]


def register_routes(app, *, login_required):
    @app.route("/api/headcover-studio/data-key", methods=["GET"])
    @login_required
    def headcover_studio_data_key():
        # the data's version is part of the address, so a browser never keeps pictures from before a change
        ver = data_version()
        base = request.url_root.rstrip("/") + f"/api/headcover-studio/data/{make_key(app.secret_key)}/v{ver}/"
        resp = jsonify({"base": base, "ver": ver})
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/api/headcover-studio/data/<key>/<path:sub>", methods=["GET"])
    def headcover_studio_data_file(key, sub):
        if not key_ok(app.secret_key, key):
            abort(404)
        sub = re.sub(r"^v[A-Za-z0-9]{1,10}/", "", sub)   # the version folder only busts the cache
        resp = send_from_directory(STUDIO_DATA_DIR, sub, max_age=CACHE_SECONDS)
        resp.headers["Cache-Control"] = f"private, max-age={CACHE_SECONDS}"
        return resp
