"""JR & Co. Needlepoint Studio, served from this server for the editor inside the Headcover Studio.

The editor (the desktop app's own code, built for the web under /needlepoint on the frontend) talks to a small
service. On the desktop that's a local FastAPI app; here it's these routes, under /api/needlepoint, with the same
paths after that prefix (/health, /api/projects, ...). Step by step:
  1. health and status (this file): the editor opens and Save hands its file to the Headcover Studio;
  2. logo to stitches (projects, convert) ported from the desktop service;
  3. thread palettes.
The AI and learning routes stay off on the web (the desktop app keeps them)."""

from flask import jsonify

PREFIX = "/api/needlepoint"
VERSION = "web-1"


def register_routes(app, *, login_required):

    @app.route(f"{PREFIX}/health", methods=["GET"])
    def needlepoint_health():
        return jsonify({"status": "ok", "app_name": "JR & Co. Needlepoint Studio", "version": VERSION,
                        "conversion_engine_version": VERSION, "app_data": "server"})

    @app.route(f"{PREFIX}/api/ai/status", methods=["GET"])
    @login_required
    def needlepoint_ai_status():
        off = {"pair_count": 0, "ready": False, "ready_threshold": 0, "message": "Learning is on the desktop app only."}
        return jsonify({"configured": False, "provider": "none", "model": None, "models": [], "learning": off,
                        "message": "AI suggestions are on the desktop app only."})

    @app.route(f"{PREFIX}/api/learning/status", methods=["GET"])
    @login_required
    def needlepoint_learning_status():
        return jsonify({"pair_count": 0, "ready": False, "ready_threshold": 0, "message": "Learning is on the desktop app only."})

    @app.route(f"{PREFIX}/api/projects", methods=["GET"])
    @login_required
    def needlepoint_projects():
        return jsonify({"projects": []})
