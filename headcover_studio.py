"""
Headcover Studio backend (/headcover-studio page).

The studio renders everything in the browser. The backend only:
  GET  /api/headcover-studio/materials   live Material Inventory names (+ vendor/color); furs = rows named "<Color> Fur"
  POST /api/headcover-studio/sheets      save a finished proof sheet into the club's customer folder
  POST /api/headcover-studio/share      the customer's copy (proof pages only, nothing about Drive) behind a QR link
  GET  /share/<token>                    public page the QR code opens (served on the app's domain as /designs/<token>)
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
NOT_CUSTOMERS = {"designtemplates", "presentationexports", "customershares"}
SHARES_FOLDER = "CustomerShares"
SHARE_TOKEN = re.compile(r"^[A-Za-z0-9_-]{16,48}$")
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


STUDIO_LOGO_FILE = "jrco-studio-logo.png"
STUDIO_COURSE_FILE = "jrco-studio-course"   # + the photo's extension


def build_presentation_pdf(pages, manifest, title="JR & Co. Presentation", extra_files=None):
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
    for name, data in (extra_files or {}).items():   # the studio logo / course photo, so designs can be redrawn later
        writer.add_attachment(name, data)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def customer_pdf(pages, club):
    """The customer's copy: the proof pages, a clean title, no manifest, no file ids, nothing internal."""
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas as rl_canvas
    from PIL import Image
    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pageCompression=1)
    c.setTitle(f"{club} – Headcover Designs by JR & Co.")
    c.setAuthor("JR & Co.")
    c.setCreator("JR & Co.")
    c.setProducer("JR & Co.")
    c.setSubject("")
    for raw in pages:
        w, h = Image.open(io.BytesIO(raw)).size
        pw, ph = w * 72.0 / PAGE_DPI, h * 72.0 / PAGE_DPI
        c.setPageSize((pw, ph))
        c.drawImage(ImageReader(io.BytesIO(raw)), 0, 0, width=pw, height=ph)
        c.showPage()
    c.save()
    return buf.getvalue()


def customer_filename(club):
    safe = re.sub(r'[\\/:*?"<>|]+', " ", club or "").strip() or "Your club"
    return f"{safe} – JR & Co. Headcover Designs.pdf"


_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>{refresh}
<style>body{{margin:0;font-family:-apple-system,Helvetica,Arial,sans-serif;background:#f5f3ee;color:#111}}
.top{{background:#000;color:#fff;padding:18px 20px;font-size:13px;letter-spacing:3px}}.top b{{font-family:Georgia,serif;font-style:italic;letter-spacing:0;font-size:22px;margin-right:12px}}
.box{{max-width:560px;margin:28px auto;padding:0 20px}}h1{{font-family:Georgia,serif;font-style:italic;font-weight:400;font-size:28px;margin:0 0 6px}}
p{{color:#555;line-height:1.5}}a.btn{{display:block;text-align:center;background:#111;color:#fff;text-decoration:none;padding:16px;border-radius:10px;font-weight:600;margin:18px 0}}
.foot{{font-size:13px;color:#777;margin-top:30px}}.foot a{{color:#111}}</style></head>
<body><div class="top"><b>JR &amp; Co.</b>HEADCOVERS</div><div class="box">{body}
<div class="foot">Questions or ready to order? <a href="mailto:info@jrcogolf.com">info@jrcogolf.com</a> · <a href="https://www.jrcogolf.com">jrcogolf.com</a></div></div></body></html>"""


def share_page(club, ready, token):
    from html import escape
    club = escape(club or "Your designs")
    if ready:
        body = (f"<h1>{club}</h1><p>Here are your headcover designs from JR &amp; Co. Open them below, "
                f"or save the PDF to your phone.</p><a class=\"btn\" href=\"{escape(token)}/file\">View your designs (PDF)</a>")
        return _PAGE.format(title=f"{club} – JR &amp; Co. Headcover Designs", refresh="", body=body)
    body = ("<h1>Your designs are on the way</h1><p>We're finishing them now. This page updates by itself, "
            "so keep it open, or come back to this link any time.</p>")
    return _PAGE.format(title="JR &amp; Co. Headcover Designs", refresh='<meta http-equiv="refresh" content="20">', body=body)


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

    def _folder_id(drive, name):
        for f in list_children(drive, CUSTOMER_PARENT_ID):
            if f.get("mimeType") == FOLDER_MIME and norm_name(f.get("name")) == norm_name(name):
                return f["id"]
        return create_folder(drive, name, CUSTOMER_PARENT_ID)

    def _share_file(drive, token):
        q = f"appProperties has {{ key='jrShare' and value='{token}' }} and trashed = false"
        res = drive.files().list(q=q, fields="files(id,name,appProperties)", pageSize=1,
                                 supportsAllDrives=True, includeItemsFromAllDrives=True).execute()
        files = res.get("files") or []
        return files[0] if files else None

    @app.route("/api/headcover-studio/share", methods=["POST"])
    @login_required
    def headcover_studio_share():
        token = (request.form.get("token") or "").strip()
        club = (request.form.get("club") or "").strip()[:120]
        if not SHARE_TOKEN.match(token):
            return jsonify({"error": "Bad share code."}), 400
        pages = []
        for i in range(60):
            f = request.files.get(f"page{i}")
            if not f:
                break
            raw = f.read()
            if not raw or len(raw) > MAX_PAGE_BYTES or not (raw[:2] == b"\xff\xd8" or raw.startswith(b"\x89PNG")):
                return jsonify({"error": f"Page {i + 1} is missing or too big."}), 400
            pages.append(raw)
        if not pages:
            return jsonify({"error": "No pages were sent."}), 400
        try:
            drive = get_drive()
            pdf = customer_pdf(pages, club)
            name = customer_filename(club)
            old = _share_file(drive, token)
            if old:   # the same link always shows the latest designs
                from googleapiclient.http import MediaIoBaseUpload
                drive.files().update(fileId=old["id"], body={"name": name, "appProperties": {"jrShare": token, "club": club}},
                                     media_body=MediaIoBaseUpload(io.BytesIO(pdf), mimetype="application/pdf"),
                                     supportsAllDrives=True).execute()
            else:
                res = upload_bytes(io.BytesIO(pdf), name, "application/pdf", _folder_id(drive, SHARES_FOLDER))
                drive.files().update(fileId=res["id"], body={"appProperties": {"jrShare": token, "club": club}},
                                     supportsAllDrives=True).execute()
            return jsonify({"ok": True, "pages": len(pages)})
        except Exception as e:   # pragma: no cover - Drive errors
            logger.exception("[headcover-studio] share failed")
            return jsonify({"error": f"Drive error: {e}"}), 500

    @app.route("/share/<token>", methods=["GET"])
    def headcover_studio_share_page(token):
        if not SHARE_TOKEN.match(token or ""):
            return app.response_class("Not found", status=404)
        try:
            f = _share_file(get_drive(), token)
        except Exception:   # pragma: no cover
            logger.exception("[headcover-studio] share page lookup failed")
            f = None
        club = ((f or {}).get("appProperties") or {}).get("club", "")
        return app.response_class(share_page(club, bool(f), token), mimetype="text/html",
                                  headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})

    @app.route("/share/<token>/file", methods=["GET"])
    def headcover_studio_share_file(token):
        if not SHARE_TOKEN.match(token or ""):
            return app.response_class("Not found", status=404)
        try:
            from googleapiclient.http import MediaIoBaseDownload
            drive = get_drive()
            f = _share_file(drive, token)
            if not f:
                return app.response_class(share_page("", False, token), mimetype="text/html", headers={"Cache-Control": "no-store"})
            buf = io.BytesIO()
            dl = MediaIoBaseDownload(buf, drive.files().get_media(fileId=f["id"], supportsAllDrives=True))
            done = False
            while not done:
                _, done = dl.next_chunk()
        except Exception:   # pragma: no cover
            logger.exception("[headcover-studio] share file failed")
            return app.response_class("Please try again in a minute.", status=503)
        from urllib.parse import quote
        club = (f.get("appProperties") or {}).get("club", "")
        fname = customer_filename(club)
        return app.response_class(buf.getvalue(), mimetype="application/pdf", headers={
            "Content-Disposition": f"inline; filename*=UTF-8''{quote(fname)}",
            "Cache-Control": "no-store", "X-Robots-Tag": "noindex"})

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
        manifest_in = manifest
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
            has_flat = isinstance(d, dict) and d.get("flatPngDriveFileId") and re.fullmatch(r"[0-9a-f]{64}", str(d.get("flatPngSha256") or ""))
            has_recipe = isinstance(d, dict) and isinstance(d.get("studio"), dict) and isinstance(d["studio"].get("spec"), dict)
            if not (has_flat or has_recipe):
                return jsonify({"error": f"Design {i + 1} has no flat or studio recipe."}), 400
            d["page"] = i + 1
        extra = {}
        logo = request.files.get("studioLogo")
        if logo:
            raw = logo.read()
            if raw.startswith(b"\x89PNG") and len(raw) <= MAX_PAGE_BYTES:
                extra[STUDIO_LOGO_FILE] = raw
        course = request.files.get("studioCourse")
        if course:
            raw = course.read()
            ext = "png" if raw.startswith(b"\x89PNG") else "jpg" if raw[:3] == b"\xff\xd8\xff" else "webp" if raw[8:12] == b"WEBP" else ""
            if ext and len(raw) <= MAX_FLAT_BYTES:
                extra[f"{STUDIO_COURSE_FILE}.{ext}"] = raw
        if any(isinstance(d.get("studio"), dict) for d in designs) and STUDIO_LOGO_FILE not in extra:
            return jsonify({"error": "The logo didn't come through with the designs."}), 400
        manifest = {
            "schemaVersion": 1,
            "presentationId": str(manifest.get("presentationId") or ""),
            "source": "headcover-studio",
            "club": club,
            "createdAt": datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z",
            "designs": designs,
        }
        studio = manifest_in.get("studio") if isinstance(manifest_in, dict) else None
        if isinstance(studio, dict):
            manifest["studio"] = {**studio, "logoFile": STUDIO_LOGO_FILE if STUDIO_LOGO_FILE in extra else "",
                                  "courseFile": next((k for k in extra if k.startswith(STUDIO_COURSE_FILE)), "")}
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
            pdf = build_presentation_pdf(pages, manifest, extra_files=extra)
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
