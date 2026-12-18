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


def register_routes(app, *, login_required, supabase=None):
    import my_dmc_chart
    my_dmc_chart.init(supabase)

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

    def _out(rows):
        return [{"code": t["code"], "name": t["name"], "hex": t["hex"], "checked": bool(t.get("checked"))} for t in rows]

    @app.route(f"{PREFIX}/dmc", methods=["GET"])
    @login_required
    def needlepoint_dmc_chart():
        """The shop's own DMC chart (only the numbers given a color so far) plus every DMC name for lookups."""
        import my_dmc_chart
        try:
            rows = my_dmc_chart.chart().all()
        except Exception:
            app.logger.exception("Reading the DMC chart failed")
            return jsonify({"error": "Your DMC chart couldn't be loaded. Try again."}), 502
        return jsonify({"threads": _out(rows), "names": my_dmc_chart.dmc_names()})

    @app.route(f"{PREFIX}/dmc", methods=["POST"])
    @login_required
    def needlepoint_dmc_save():
        """Add or update threads on the chart: {"threads": [{"code", "hex", "name"?}]}."""
        import my_dmc_chart
        rows = (request.get_json(silent=True) or {}).get("threads") or []
        try:
            saved = my_dmc_chart.chart().save(rows)
        except Exception:
            app.logger.exception("Saving the DMC chart failed")
            return jsonify({"error": "The DMC chart couldn't be saved. Try again."}), 500
        return jsonify({"threads": _out(saved)})

    @app.route(f"{PREFIX}/dmc/<code>/checked", methods=["POST"])
    @login_required
    def needlepoint_dmc_checked(code):
        """Mark a thread checked against the real DMC thread (or take the mark off): {"checked": true|false}."""
        import my_dmc_chart
        on = bool((request.get_json(silent=True) or {}).get("checked", True))
        try:
            return jsonify({"threads": _out(my_dmc_chart.chart().set_checked(code, on))})
        except Exception:
            app.logger.exception("Marking a DMC thread checked failed")
            return jsonify({"error": "That couldn't be saved. Try again."}), 500

    @app.route(f"{PREFIX}/dmc/<code>", methods=["DELETE"])
    @login_required
    def needlepoint_dmc_remove(code):
        import my_dmc_chart
        return jsonify({"threads": _out(my_dmc_chart.chart().remove(code))})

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
