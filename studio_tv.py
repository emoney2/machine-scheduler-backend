"""Studio on the TV: the Headcover Studio sends the design on screen (a full-quality picture) to a 4-digit TV code,
and a TV signed in to the scheduler shows it full screen at /headcover-studio/tv, following along within a second.
Kept in /tmp: a TV picks up the next design sent after a restart."""
import json
import os
import re
import time

from flask import jsonify, request, send_file

DIR = "/tmp/studio-tv"
MAX_BYTES = 25 * 1024 * 1024
CODE = re.compile(r"^\d{4}$")


def _paths(code):
    return os.path.join(DIR, f"{code}.img"), os.path.join(DIR, f"{code}.json")


def register_routes(app, *, login_required):
    os.makedirs(DIR, exist_ok=True)

    @app.route("/api/studio-tv/<code>", methods=["POST"], endpoint="studio_tv_put")
    @login_required
    def studio_tv_put(code):
        if not CODE.match(code):
            return jsonify({"error": "bad code"}), 400
        f = request.files.get("image")
        if not f:
            return jsonify({"error": "no image"}), 400
        data = f.read(MAX_BYTES + 1)
        if not data or len(data) > MAX_BYTES:
            return jsonify({"error": "image too big"}), 413
        try:
            meta = json.loads(request.form.get("meta") or "{}")
        except ValueError:
            meta = {}
        img, state = _paths(code)
        os.makedirs(DIR, exist_ok=True)
        with open(img + ".tmp", "wb") as out:
            out.write(data)
        os.replace(img + ".tmp", img)
        seq = time.time_ns() // 1000   # microseconds: exact in JavaScript too
        with open(state + ".tmp", "w") as out:
            json.dump({"seq": seq, "type": f.mimetype or "image/jpeg", "meta": meta}, out)
        os.replace(state + ".tmp", state)
        return jsonify({"seq": seq})

    @app.route("/api/studio-tv/<code>/state", methods=["GET"], endpoint="studio_tv_state")
    @login_required
    def studio_tv_state(code):
        if not CODE.match(code):
            return jsonify({"error": "bad code"}), 400
        try:
            with open(_paths(code)[1]) as fh:
                st = json.load(fh)
        except (OSError, ValueError):
            st = {"seq": 0}
        r = jsonify(st)
        r.headers["Cache-Control"] = "no-store"
        return r

    @app.route("/api/studio-tv/<code>/frame", methods=["GET"], endpoint="studio_tv_frame")
    @login_required
    def studio_tv_frame(code):
        if not CODE.match(code):
            return jsonify({"error": "bad code"}), 400
        img, state = _paths(code)
        if not os.path.exists(img):
            return jsonify({"error": "nothing yet"}), 404
        try:
            with open(state) as fh:
                kind = json.load(fh).get("type") or "image/jpeg"
        except (OSError, ValueError):
            kind = "image/jpeg"
        r = send_file(img, mimetype=kind, max_age=0)
        r.headers["Cache-Control"] = "private, max-age=31536000, immutable"   # each picture has its own ?s= address
        return r
