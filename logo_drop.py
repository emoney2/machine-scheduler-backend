"""Logo drop: a customer scans the QR code on the back of the tablet, picks their logo on their phone, and it shows up in
the Headcover Studio on that tablet within a second, ready to tap into a design. No account needed to send; only a
signed-in Studio can see what was sent. Kept for 3 days (memory and /tmp), newest 60 per tablet."""
import json
import os
import re
import threading
import time
import uuid

from flask import jsonify, request

DIR = "/tmp/logo-drop"
KEY = re.compile(r"^\d{4}$|^[A-Za-z0-9]{6,24}$")
MAX_BYTES = 30 * 1024 * 1024
KEEP = 60
KEEP_SECONDS = 3 * 24 * 3600
PER_HOUR = 60
OK_TYPES = re.compile(r"^(image/|application/pdf$|application/postscript$|application/illustrator$)")
_LOCK = threading.Lock()
_DROP = {}       # key -> {"items": [meta...], "seq": int, "recent": [times]}


def _box(key):
    with _LOCK:
        b = _DROP.get(key)
        if b is None:
            b = _DROP[key] = {"items": [], "seq": 0, "recent": []}
            try:   # what was sent before a restart
                with open(os.path.join(DIR, key, "index.json")) as fh:
                    b["items"] = json.load(fh)
                    b["seq"] = max([i.get("seq", 0) for i in b["items"]] or [0])
            except (OSError, ValueError):
                pass
        return b


def _save_index(key, b):
    try:
        os.makedirs(os.path.join(DIR, key), exist_ok=True)
        with open(os.path.join(DIR, key, "index.json.tmp"), "w") as fh:
            json.dump(b["items"], fh)
        os.replace(os.path.join(DIR, key, "index.json.tmp"), os.path.join(DIR, key, "index.json"))
    except OSError:
        pass


def register_routes(app, *, login_required):
    os.makedirs(DIR, exist_ok=True)

    # the customer's phone: no sign-in
    @app.route("/api/logo-drop/<key>", methods=["POST"], endpoint="logo_drop_put")
    def logo_drop_put(key):
        if not KEY.match(key):
            return jsonify({"error": "This QR code isn't right. Ask us for a new one."}), 400
        files = [f for f in request.files.getlist("logo") if f and f.filename]
        if not files:
            return jsonify({"error": "Pick a logo first."}), 400
        name = re.sub(r"\s+", " ", (request.form.get("name") or "")).strip()[:80]
        b = _box(key)
        now = time.time()
        with _LOCK:
            b["recent"] = [t for t in b["recent"] if now - t < 3600]
            if len(b["recent"]) + len(files) > PER_HOUR:
                return jsonify({"error": "Too many logos sent just now. Try again in a few minutes."}), 429
        added = []
        for f in files[:10]:
            data = f.read(MAX_BYTES + 1)
            if not data:
                continue
            if len(data) > MAX_BYTES:
                return jsonify({"error": f"{f.filename} is too big (30 MB at most)."}), 413
            kind = (f.mimetype or "").lower()
            if not OK_TYPES.match(kind):
                low = f.filename.lower()
                kind = ("application/pdf" if low.endswith(".pdf") else "image/svg+xml" if low.endswith(".svg")
                        else "application/postscript" if low.endswith((".eps", ".epsf", ".ai")) else "")
            if not kind:
                return jsonify({"error": f"{f.filename} isn't a picture. Send a photo, screenshot, PNG, JPG, PDF or EPS."}), 415
            iid = uuid.uuid4().hex[:12]
            try:
                os.makedirs(os.path.join(DIR, key), exist_ok=True)
                with open(os.path.join(DIR, key, iid), "wb") as out:
                    out.write(data)
            except OSError:
                return jsonify({"error": "Couldn't save it. Try again."}), 500
            with _LOCK:
                b["seq"] += 1
                meta = {"id": iid, "seq": b["seq"], "name": name, "file": f.filename[:120], "type": kind,
                        "bytes": len(data), "at": int(now * 1000)}
                b["items"].append(meta)
                b["recent"].append(now)
                gone = [i for i in b["items"][:-KEEP]] + [i for i in b["items"] if now * 1000 - i["at"] > KEEP_SECONDS * 1000]
                b["items"] = [i for i in b["items"] if i not in gone]
            for g in gone:
                try:
                    os.remove(os.path.join(DIR, key, g["id"]))
                except OSError:
                    pass
            added.append(meta)
        _save_index(key, b)
        return jsonify({"ok": True, "count": len(added)})

    # the Studio: waits for new logos (answered the moment one arrives)
    @app.route("/api/logo-drop/<key>/list", methods=["GET"], endpoint="logo_drop_list")
    @login_required
    def logo_drop_list(key):
        if not KEY.match(key):
            return jsonify({"error": "bad key"}), 400
        b = _box(key)
        try:
            since = int(request.args.get("since") or -1)
        except ValueError:
            since = -1
        wait = min(float(request.args.get("wait") or 0), 25.0)
        end = time.time() + wait
        while b["seq"] <= since and time.time() < end:
            time.sleep(0.15)
        r = jsonify({"seq": b["seq"], "items": b["items"][-KEEP:]})
        r.headers["Cache-Control"] = "no-store"
        return r

    @app.route("/api/logo-drop/<key>/file/<iid>", methods=["GET"], endpoint="logo_drop_file")
    @login_required
    def logo_drop_file(key, iid):
        if not KEY.match(key) or not re.match(r"^[0-9a-f]{12}$", iid):
            return jsonify({"error": "bad key"}), 400
        meta = next((i for i in _box(key)["items"] if i["id"] == iid), None)
        path = os.path.join(DIR, key, iid)
        if not meta or not os.path.exists(path):
            return jsonify({"error": "gone"}), 404
        with open(path, "rb") as fh:
            r = app.response_class(fh.read(), mimetype=meta["type"])
        r.headers["Cache-Control"] = "private, max-age=86400"
        return r

    @app.route("/api/logo-drop/<key>/file/<iid>", methods=["DELETE"], endpoint="logo_drop_delete")
    @login_required
    def logo_drop_delete(key, iid):
        if not KEY.match(key):
            return jsonify({"error": "bad key"}), 400
        b = _box(key)
        with _LOCK:
            b["items"] = [i for i in b["items"] if i["id"] != iid]
            b["seq"] += 1
        try:
            os.remove(os.path.join(DIR, key, iid))
        except OSError:
            pass
        _save_index(key, b)
        return jsonify({"ok": True})
