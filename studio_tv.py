"""Studio on the TV: the Headcover Studio sends pictures of its designs to a 4-digit TV code ahead of time, then
"show this one" as you swipe, so a TV signed in at /headcover-studio/tv flips instantly. The TV waits on /state
(answered the moment something changes), so there's no polling delay. Kept in memory: one worker (eventlet)."""
import json
import re
import threading
import time
from collections import OrderedDict

from flask import jsonify, request

MAX_BYTES = 25 * 1024 * 1024
MAX_FRAMES = 400           # pictures per TV code, oldest dropped first
MAX_CODE_BYTES = 150 * 1024 * 1024
MAX_HTML = 8 * 1024 * 1024
CODE = re.compile(r"^\d{4}$")
KEY = re.compile(r"^[A-Za-z0-9._-]{1,120}$")
_TV = {}
_LOCK = threading.Lock()


def _tv(code):
    with _LOCK:
        t = _TV.get(code)
        if not t:
            t = _TV[code] = {"seq": 0, "key": None, "meta": {}, "near": [], "frames": OrderedDict(), "bytes": 0, "dom": None}
        return t


def _show(t, key, meta, near):
    t["dom"] = None   # a design picture replaces the whole-Studio copy
    t["key"], t["meta"], t["near"] = key, meta or {}, [k for k in (near or []) if k in t["frames"]][:8]
    t["seq"] = time.time_ns() // 1000   # microseconds: exact in JavaScript too


def _no_store(r):
    r.headers["Cache-Control"] = "no-store"
    return r


def register_routes(app, *, login_required):

    def _put_frame(code, key):
        f = request.files.get("image")
        if not f:
            return None, (jsonify({"error": "no image"}), 400)
        data = f.read(MAX_BYTES + 1)
        if not data or len(data) > MAX_BYTES:
            return None, (jsonify({"error": "image too big"}), 413)
        t = _tv(code)
        with _LOCK:
            old = t["frames"].get(key)
            if old:
                t["bytes"] -= len(old[0])
            t["frames"][key] = (data, f.mimetype or "image/jpeg")
            t["frames"].move_to_end(key)
            t["bytes"] += len(data)
            while len(t["frames"]) > 1 and (len(t["frames"]) > MAX_FRAMES or t["bytes"] > MAX_CODE_BYTES):
                _, gone = t["frames"].popitem(last=False)
                t["bytes"] -= len(gone[0])
        return t, None

    def _meta():
        try:
            return json.loads(request.form.get("meta") or "{}")
        except ValueError:
            return {}

    @app.route("/api/studio-tv/<code>/frame/<key>", methods=["POST"], endpoint="studio_tv_put_key")
    @login_required
    def studio_tv_put_key(code, key):
        if not CODE.match(code) or not KEY.match(key):
            return jsonify({"error": "bad code"}), 400
        t, err = _put_frame(code, key)
        if err:
            return err
        if request.form.get("show") == "1":
            try:
                near = json.loads(request.form.get("near") or "[]")
            except ValueError:
                near = []
            _show(t, key, _meta(), near)
        return jsonify({"ok": True, "seq": t["seq"]})

    @app.route("/api/studio-tv/<code>/show", methods=["POST"], endpoint="studio_tv_show")
    @login_required
    def studio_tv_show(code):
        if not CODE.match(code):
            return jsonify({"error": "bad code"}), 400
        body = request.get_json(silent=True) or {}
        key = str(body.get("key") or "")
        t = _tv(code)
        if key not in t["frames"]:
            return jsonify({"missing": True}), 409
        _show(t, key, body.get("meta"), body.get("near"))
        return jsonify({"ok": True, "seq": t["seq"]})

    # older Studio tabs: one picture, shown at once
    @app.route("/api/studio-tv/<code>", methods=["POST"], endpoint="studio_tv_put")
    @login_required
    def studio_tv_put(code):
        if not CODE.match(code):
            return jsonify({"error": "bad code"}), 400
        key = f"one-{time.time_ns() // 1000}"
        t, err = _put_frame(code, key)
        if err:
            return err
        _show(t, key, _meta(), [])
        return jsonify({"seq": t["seq"]})

    # the whole Studio screen: its layout as HTML (pictures sent separately, once), drawn again by the TV
    @app.route("/api/studio-tv/<code>/dom", methods=["POST"], endpoint="studio_tv_dom")
    @login_required
    def studio_tv_dom(code):
        if not CODE.match(code):
            return jsonify({"error": "bad code"}), 400
        if (request.content_length or 0) > MAX_HTML:
            return jsonify({"error": "too big"}), 413
        body = request.get_json(silent=True) or {}
        html = body.get("html")
        if not isinstance(html, str):
            return jsonify({"error": "no screen"}), 400
        t = _tv(code)
        t["dom"] = {"html": html, "w": int(body.get("w") or 1280), "h": int(body.get("h") or 800),
                    "bodyClass": str(body.get("bodyClass") or "")[:500], "htmlClass": str(body.get("htmlClass") or "")[:500],
                    "pointer": body.get("pointer")}
        t["seq"] = time.time_ns() // 1000
        return jsonify({"ok": True, "seq": t["seq"]})

    @app.route("/api/studio-tv/<code>/state", methods=["GET"], endpoint="studio_tv_state")
    @login_required
    def studio_tv_state(code):
        if not CODE.match(code):
            return jsonify({"error": "bad code"}), 400
        t = _tv(code)
        try:
            since = int(request.args.get("since") or 0)
        except ValueError:
            since = 0
        wait = min(float(request.args.get("wait") or 0), 25.0)
        end = time.time() + wait
        while t["seq"] == since and time.time() < end:   # answered the moment the Studio shows something new
            time.sleep(0.04)
        if t.get("dom"):
            return _no_store(jsonify({"seq": t["seq"], "mode": "dom", **t["dom"]}))
        return _no_store(jsonify({"seq": t["seq"], "mode": "frame", "key": t["key"], "meta": t["meta"], "near": t["near"]}))

    @app.route("/api/studio-tv/<code>/frame/<key>", methods=["GET"], endpoint="studio_tv_frame_key")
    @login_required
    def studio_tv_frame_key(code, key):
        if not CODE.match(code) or not KEY.match(key):
            return jsonify({"error": "bad code"}), 400
        got = _tv(code)["frames"].get(key)
        if not got:
            return jsonify({"error": "gone"}), 404
        r = app.response_class(got[0], mimetype=got[1])
        r.headers["Cache-Control"] = "private, max-age=86400, immutable"   # a key's picture never changes
        return r

    @app.route("/api/studio-tv/<code>/frame", methods=["GET"], endpoint="studio_tv_frame")
    @login_required
    def studio_tv_frame(code):
        if not CODE.match(code):
            return jsonify({"error": "bad code"}), 400
        t = _tv(code)
        got = t["frames"].get(t["key"]) if t["key"] else None
        if not got:
            return jsonify({"error": "nothing yet"}), 404
        r = app.response_class(got[0], mimetype=got[1])
        r.headers["Cache-Control"] = "private, max-age=31536000, immutable"
        return r
