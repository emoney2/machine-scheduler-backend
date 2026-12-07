"""JR & Co. Needlepoint Studio, served from this server for the editor inside the Headcover Studio.

The editor (the desktop app's own code, built for the web under /needlepoint on the frontend) talks to a small
service. On the desktop that's a local FastAPI app; here it's these routes, under /api/needlepoint, with the same
paths after that prefix (/health, /api/projects, ...). Step by step:
  1. health and status (this file): the editor opens and Save hands its file to the Headcover Studio;
  2. logo to stitches (projects, convert) ported from the desktop service;
  3. thread palettes.
The AI and learning routes stay off on the web (the desktop app keeps them)."""

from flask import jsonify, request

PREFIX = "/api/needlepoint"
VERSION = "web-1"


def register_routes(app, *, login_required):

    @app.route(f"{PREFIX}/ai-logo", methods=["POST"])
    @login_required
    def needlepoint_ai_logo():
        """Logo to needlepoint: 3 AI drafts, each snapped to the stitch grid and to DMC threads."""
        import needlepoint_ai
        f = request.files.get("file")
        if not f:
            return jsonify({"error": "Add a logo first."}), 400
        raw = f.read()
        if len(raw) > 15 * 1024 * 1024:
            return jsonify({"error": "That logo file is too big."}), 400
        product = (request.form.get("product") or "belt").strip()
        try:
            rows = int(request.form.get("rows") or 0) or None
        except ValueError:
            rows = None
        try:
            return jsonify(needlepoint_ai.make_drafts(raw, product, rows))
        except needlepoint_ai.NeedlepointAIError as e:
            return jsonify({"error": str(e)}), 502
        except Exception:
            app.logger.exception("Needlepoint AI logo failed")
            return jsonify({"error": "Something went wrong making the drafts. Try again."}), 500

    @app.route(f"{PREFIX}/dmc", methods=["GET"])
    @login_required
    def needlepoint_dmc_chart():
        """Every DMC thread with the colors measured from JR & Co.'s own card, for thread pickers."""
        from dmc_colors import load_dmc_chart
        return jsonify({"threads": [{"code": c["code"], "name": c["name"], "hex": c["hex"]} for c in load_dmc_chart()]})

    @app.route(f"{PREFIX}/ai-logo/status", methods=["GET"])
    @login_required
    def needlepoint_ai_logo_status():
        import needlepoint_ai
        return jsonify({"ready": bool(needlepoint_ai.api_key())})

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
