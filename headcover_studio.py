"""
Headcover Studio backend (/headcover-studio page).

The studio renders everything in the browser. The backend only:
  GET  /api/headcover-studio/materials   live Material Inventory names (+ vendor/color); furs = rows named "<Color> Fur"
  POST /api/headcover-studio/sheets      save a finished proof sheet into the club's customer folder
  GET  /api/headcover-studio/fetch-image  fetch a logo picture by link for the paste button (sites block the browser)
  POST /api/headcover-studio/flats       store one design's flat PNG in Design/PresentationExports (-> Drive id + sha256)
  POST /api/headcover-studio/presentation  build the multi-page JR presentation PDF (one proof per page, with the
                                         jrco-manifest.json attachment the order form reads) into the customer folder
  GET  /api/headcover-studio/sheets      list sheets already saved for a club

Customer folders are the club folders in My Drive / Design (e.g. "Atlanta Athletic Club",
"ColoradoGolfClub"). Names are matched ignoring spaces, punctuation, case and the usual
abbreviations (CC = Country Club, GC = Golf Club). If there is no exact match the page is
given the closest folders to choose from, or it can ask to create Design/<Club>.

Routes are registered from server.py with register_routes(app, ...), so this module has no
import-time dependency on server.py.
"""
import datetime
import difflib
import hashlib
import io
import json
import os
import re

from flask import jsonify, request

# My Drive / Design (holds one folder per customer)
CUSTOMER_PARENT_ID = (
    os.environ.get("HEADCOVER_CUSTOMER_PARENT_ID") or "1ByURKxvYfdOvdlpCZRZVtB-ps15KYADR"
).strip()
# folders in Design that are not customers
NOT_CUSTOMERS = {"designtemplates", "presentationexports"}
FOLDER_MIME = "application/vnd.google-apps.folder"
MAX_SHEET_BYTES = 25 * 1024 * 1024
MAX_FLAT_BYTES = 60 * 1024 * 1024
MAX_PAGE_BYTES = 8 * 1024 * 1024
EXPORTS_FOLDER = "PresentationExports"
PAGE_DPI = 144   # proof pages are 1536 px wide -> 10.67 in

_ABBREV = [
    (r"\bg\s*&\s*cc\b", "golf and country club"),
    (r"\bt\s*&\s*cc\b", "tennis and country club"),
    (r"\bcc\b", "country club"),
    (r"\bgc\b", "golf club"),
    (r"\bg\s*&\s*c\b", "golf and country"),
]


def norm_name(name):
    """'Greenville CC' and 'Greenville Country Club' -> 'greenvillecountryclub'."""
    # split CamelCase folder names first: 'ColoradoGolfClub' -> 'colorado golf club'
    s = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(name or "")).lower().strip()
    for rx, full in _ABBREV:
        s = re.sub(rx, full, s)
    s = s.replace("&", " and ")
    s = re.sub(r"^the\s+", "", s)
    return re.sub(r"[^a-z0-9]+", "", s)


def match_folder(club, folders):
    """folders: [{id, name}]. Returns (exact_folder_or_None, [closest candidates])."""
    want = norm_name(club)
    if not want:
        return None, []
    pool = [f for f in folders if norm_name(f["name"]) not in NOT_CUSTOMERS]
    for f in pool:
        if norm_name(f["name"]) == want:
            return f, []
    scored = []
    for f in pool:
        n = norm_name(f["name"])
        r = difflib.SequenceMatcher(None, want, n).ratio()
        if n and (n in want or want in n):
            r = max(r, 0.8)
        if r >= 0.55:
            scored.append((r, f))
    scored.sort(key=lambda t: -t[0])
    return None, [{"id": f["id"], "name": f["name"]} for _, f in scored[:5]]


def sheet_filename(club, kind, existing_names, today=None):
    today = today or datetime.date.today()
    label = "Picks" if kind == "picks" else "Concepts"
    safe = re.sub(r'[\\/:*?"<>|]+', " ", club).strip() or "Club"
    base = f"{safe} – Headcover {label} – {today.isoformat()}"
    name, n = f"{base}.png", 2
    taken = set(existing_names or [])
    while name in taken:
        name = f"{base} ({n}).png"
        n += 1
    return name


MAX_IMAGE_BYTES = 20 * 1024 * 1024


def _public_host(host):
    """True only for hosts that resolve to public addresses (no localhost / private network / metadata)."""
    import ipaddress
    import socket
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            return False
    return bool(infos)


def fetch_image(url, *, get=None, max_bytes=MAX_IMAGE_BYTES, hops=4):
    """Download a picture by link for the logo paste. -> (bytes, mimetype). Raises ValueError with a message."""
    from urllib.parse import urljoin, urlparse
    import requests
    get = get or requests.get
    for _ in range(hops):
        u = urlparse(url)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise ValueError("That isn't a web link.")
        if not _public_host(u.hostname):
            raise ValueError("That link can't be fetched.")
        r = get(url, stream=True, timeout=12, allow_redirects=False,
                headers={"User-Agent": "Mozilla/5.0 (JR Headcover Studio)", "Accept": "image/*,*/*;q=0.5"})
        if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("Location"):
            url = urljoin(url, r.headers["Location"])
            continue
        if r.status_code != 200:
            raise ValueError(f"The site answered {r.status_code}.")
        mime = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        data = b""
        for chunk in r.iter_content(65536):
            data += chunk
            if len(data) > max_bytes:
                raise ValueError("That picture is too big.")
        if not mime.startswith("image/"):
            sig = data[:12]
            if sig.startswith(b"\x89PNG"):
                mime = "image/png"
            elif sig[:3] == b"\xff\xd8\xff":
                mime = "image/jpeg"
            elif sig[:4] == b"RIFF" and sig[8:12] == b"WEBP":
                mime = "image/webp"
            elif sig[:3] == b"GIF":
                mime = "image/gif"
            else:
                raise ValueError("That link isn't a picture.")
        if mime == "image/svg+xml":
            raise ValueError("SVG logos can't be used; copy the picture instead.")
        return data, mime
    raise ValueError("Too many redirects.")


def presentation_filename(club, kind, existing_names, today=None):
    today = today or datetime.date.today()
    label = "Picks" if kind == "picks" else "Concepts"
    safe = re.sub(r'[\\/:*?"<>|]+', " ", club).strip() or "Club"
    base = f"{safe} – Headcover {label} – {today.isoformat()}"
    name, n = f"{base}.pdf", 2
    taken = set(existing_names or [])
    while name in taken:
        name = f"{base} ({n}).pdf"
        n += 1
    return name


def build_presentation_pdf(pages, manifest, title="JR & Co. Presentation"):
    """pages: [jpeg/png bytes], one proof per page. Returns PDF bytes with jrco-manifest.json attached
    (the same handoff the Photoshop presentation exporter makes, so the order form reads it)."""
    from PIL import Image
    from pypdf import PdfWriter
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas as rl_canvas

    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pageCompression=1)
    c.setTitle(title or "JR & Co. Presentation")
    c.setSubject(f"jrco-presentation:{manifest.get('presentationId', '')}")
    c.setAuthor("JR & Co.")
    c.setCreator("JR & Co. Headcover Studio")
    for raw in pages:
        w, h = Image.open(io.BytesIO(raw)).size
        pw, ph = w * 72.0 / PAGE_DPI, h * 72.0 / PAGE_DPI
        c.setPageSize((pw, ph))
        c.drawImage(ImageReader(io.BytesIO(raw)), 0, 0, width=pw, height=ph)
        c.showPage()
    c.save()
    writer = PdfWriter(clone_from=io.BytesIO(buf.getvalue()))
    writer.add_attachment("jrco-manifest.json", json.dumps(manifest, indent=1).encode("utf-8"))
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def register_routes(app, *, login_required, get_drive, send_cached_json, material_rows,
                    list_children, create_folder, upload_bytes, logger):
    """Wire the Headcover Studio routes into the Flask app (called once from server.py)."""

    def _customer_folders(drive):
        return [{"id": f["id"], "name": f["name"]}
                for f in list_children(drive, CUSTOMER_PARENT_ID) if f.get("mimeType") == FOLDER_MIME]

    def _resolve_customer_folder(drive, club):
        """-> (folder, created, None) or (None, False, candidates) when the person must pick."""
        folders = _customer_folders(drive)
        folder_id = (request.form.get("folderId") or "").strip()
        if folder_id:
            folder = next((f for f in folders if f["id"] == folder_id), None)
            if not folder:
                raise ValueError("That folder isn't in Design any more.")
            return folder, False, None
        folder, candidates = match_folder(club, folders)
        if folder:
            return folder, False, None
        if request.form.get("create") != "1" and candidates:
            # close but not exact: let the person pick, so we don't make a near-duplicate folder
            return None, False, candidates
        folder = {"id": create_folder(drive, club, CUSTOMER_PARENT_ID), "name": club}
        logger.info("[headcover-studio] created customer folder Design/%s", club)
        return folder, True, None

    def _exports_folder_id(drive):
        for f in list_children(drive, CUSTOMER_PARENT_ID):
            if f.get("mimeType") == FOLDER_MIME and norm_name(f.get("name")) == norm_name(EXPORTS_FOLDER):
                return f["id"]
        return create_folder(drive, EXPORTS_FOLDER, CUSTOMER_PARENT_ID)

    @app.route("/api/headcover-studio/fetch-image", methods=["GET"])
    @login_required
    def headcover_studio_fetch_image():
        try:
            data, mime = fetch_image((request.args.get("url") or "").strip())
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        except Exception as e:   # pragma: no cover - network errors
            logger.warning("[headcover-studio] fetch-image failed: %s", e)
            return jsonify({"error": "Couldn't reach that site."}), 502
        return app.response_class(data, mimetype=mime, headers={"Cache-Control": "no-store"})

    @app.route("/api/headcover-studio/flats", methods=["POST"])
    @login_required
    def headcover_studio_save_flat():
        up = request.files.get("file")
        data = up.read() if up else b""
        if not data or len(data) > MAX_FLAT_BYTES or not data.startswith(b"\x89PNG"):
            return jsonify({"error": "The flat must be a PNG under 60 MB."}), 400
        name = re.sub(r'[\\/:*?"<>|]+', " ", (request.form.get("name") or "flat").strip())[:120] or "flat"
        name = re.sub(r"\.png$", "", name, flags=re.I)
        sha = hashlib.sha256(data).hexdigest()
        name = f"{name}__{sha[:32]}.png"   # <design>__<artworkVersion>.png, like the Photoshop exporter
        try:
            drive = get_drive()
            res = upload_bytes(io.BytesIO(data), name, "image/png", _exports_folder_id(drive), resumable=len(data) > 5 * 1024 * 1024)
            return jsonify({"ok": True, "fileId": res["id"], "sha256": sha, "fileName": name})
        except Exception as e:   # pragma: no cover - Drive errors
            logger.exception("[headcover-studio] save flat failed")
            return jsonify({"error": f"Drive error: {e}"}), 500

    @app.route("/api/headcover-studio/presentation", methods=["POST"])
    @login_required
    def headcover_studio_save_presentation():
        club = (request.form.get("club") or "").strip()
        if not club:
            return jsonify({"error": "Type the club name first."}), 400
        try:
            manifest = json.loads(request.form.get("manifest") or "{}")
        except ValueError:
            return jsonify({"error": "Bad design list."}), 400
        designs = manifest.get("designs") if isinstance(manifest, dict) else None
        if not isinstance(designs, list) or not designs:
            return jsonify({"error": "No designs were sent."}), 400
        pages = []
        for i in range(len(designs)):
            f = request.files.get(f"page{i}")
            raw = f.read() if f else b""
            if not raw or len(raw) > MAX_PAGE_BYTES or not (raw[:2] == b"\xff\xd8" or raw.startswith(b"\x89PNG")):
                return jsonify({"error": f"Proof page {i + 1} is missing or too big."}), 400
            pages.append(raw)
        for i, d in enumerate(designs):
            if not isinstance(d, dict) or not d.get("flatPngDriveFileId") or not re.fullmatch(r"[0-9a-f]{64}", str(d.get("flatPngSha256") or "")):
                return jsonify({"error": f"Design {i + 1} has no stored flat."}), 400
            d["page"] = i + 1
        manifest = {
            "schemaVersion": 1,
            "presentationId": str(manifest.get("presentationId") or ""),
            "source": "headcover-studio",
            "club": club,
            "createdAt": datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z",
            "designs": designs,
        }
        kind = (request.form.get("kind") or "concepts").strip().lower()
        try:
            drive = get_drive()
            try:
                folder, created, candidates = _resolve_customer_folder(drive, club)
            except ValueError as e:
                return jsonify({"error": str(e)}), 400
            if not folder:
                return jsonify({"needsChoice": True, "candidates": candidates})
            existing = [f.get("name", "") for f in list_children(drive, folder["id"])]
            fname = presentation_filename(club, kind, existing)
            pdf = build_presentation_pdf(pages, manifest)
            res = upload_bytes(io.BytesIO(pdf), fname, "application/pdf", folder["id"], resumable=len(pdf) > 5 * 1024 * 1024)
            try:
                drive.files().update(fileId=res["id"], body={"description": "JR & Co. Headcover Studio presentation (upload this PDF on the order form)"},
                                     supportsAllDrives=True).execute()
            except Exception:
                logger.warning("[headcover-studio] could not set description on %s", res.get("id"))
            return jsonify({
                "ok": True, "fileId": res.get("id"), "fileName": fname, "webViewLink": res.get("webViewLink"),
                "folderId": folder["id"], "folderName": folder["name"], "createdFolder": created, "pages": len(pages),
            })
        except Exception as e:   # pragma: no cover - Drive errors
            logger.exception("[headcover-studio] save presentation failed")
            return jsonify({"error": f"Drive error: {e}"}), 500

    @app.route("/api/headcover-studio/materials", methods=["GET"])
    @login_required
    def headcover_studio_materials():
        def build():
            mats = []
            for r in material_rows() or []:
                mats.append({"name": r.get("name", ""), "vendor": r.get("vendor", ""), "color": r.get("color", "")})
            # Furs are Material Inventory rows named "<Color> Fur" (e.g. "Navy Blue Fur").
            furs = [m["name"] for m in mats if re.search(r"\bfur\b", m["name"], re.I)]
            return {"materials": mats, "furs": furs}

        return send_cached_json("headcover:materials", 300, build)

    @app.route("/api/headcover-studio/sheets", methods=["GET"])
    @login_required
    def headcover_studio_list_sheets():
        club = (request.args.get("club") or "").strip()
        if not club:
            return jsonify({"error": "club required"}), 400
        try:
            drive = get_drive()
            folder, candidates = match_folder(club, _customer_folders(drive))
            if not folder:
                return jsonify({"folder": None, "candidates": candidates, "sheets": []})
            files = [f for f in list_children(drive, folder["id"])
                     if f.get("mimeType") != FOLDER_MIME and "Headcover" in f.get("name", "")]
            return jsonify({"folder": folder, "sheets": files})
        except Exception as e:   # pragma: no cover - Drive errors
            logger.exception("[headcover-studio] list sheets failed")
            return jsonify({"error": str(e)}), 500

    @app.route("/api/headcover-studio/sheets", methods=["POST"])
    @login_required
    def headcover_studio_save_sheet():
        club = (request.form.get("club") or "").strip()
        up = request.files.get("file")
        if not club:
            return jsonify({"error": "Type the club name first."}), 400
        if not up:
            return jsonify({"error": "No sheet image was sent."}), 400
        data = up.read()
        if not data or len(data) > MAX_SHEET_BYTES or not data.startswith(b"\x89PNG"):
            return jsonify({"error": "The sheet must be a PNG under 25 MB."}), 400
        kind = (request.form.get("kind") or "concepts").strip().lower()
        try:
            drive = get_drive()
            folders = _customer_folders(drive)
            created = False
            folder_id = (request.form.get("folderId") or "").strip()
            if folder_id:
                folder = next((f for f in folders if f["id"] == folder_id), None)
                if not folder:
                    return jsonify({"error": "That folder isn't in Design any more."}), 400
            else:
                folder, candidates = match_folder(club, folders)
                if not folder:
                    if request.form.get("create") != "1" and candidates:
                        # close but not exact: let the person pick, so we don't make a near-duplicate folder
                        return jsonify({"needsChoice": True, "candidates": candidates})
                    folder = {"id": create_folder(drive, club, CUSTOMER_PARENT_ID), "name": club}
                    created = True
                    logger.info("[headcover-studio] created customer folder Design/%s", club)
            existing = [f.get("name", "") for f in list_children(drive, folder["id"])]
            fname = sheet_filename(club, kind, existing)
            res = upload_bytes(io.BytesIO(data), fname, "image/png", folder["id"])
            desc = "; ".join(x for x in [
                "JR & Co. Headcover Studio proof sheet",
                f"Materials: {request.form.get('materials')}" if request.form.get("materials") else "",
                f"Fur: {request.form.get('fur')}" if request.form.get("fur") else "",
            ] if x)
            try:
                drive.files().update(fileId=res["id"], body={"description": desc}, supportsAllDrives=True).execute()
            except Exception:
                logger.warning("[headcover-studio] could not set description on %s", res.get("id"))
            return jsonify({
                "ok": True, "fileId": res.get("id"), "fileName": fname, "webViewLink": res.get("webViewLink"),
                "folderId": folder["id"], "folderName": folder["name"], "createdFolder": created,
            })
        except Exception as e:   # pragma: no cover - Drive errors
            logger.exception("[headcover-studio] save sheet failed")
            return jsonify({"error": f"Drive error: {e}"}), 500
