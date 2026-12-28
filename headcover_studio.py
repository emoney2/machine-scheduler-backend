"""
Headcover Studio backend (/headcover-studio page).

The studio renders everything in the browser. The backend only:
  GET  /api/headcover-studio/materials   live Material Inventory names (+ vendor/color); furs = rows named "<Color> Fur"
  POST /api/headcover-studio/sheets      save a finished proof sheet into the club's customer folder
  POST /api/headcover-studio/share      the customer's copy (proof pages only, nothing about Drive) behind a QR link
  GET  /share/<token>                    public page the QR code opens (served on the app's domain as /designs/<token>)
  POST /api/headcover-studio/design-number         next design number (D1001, D1002, …) for a session
  POST /api/headcover-studio/studio-session        keep a whole studio session under its design number
  GET  /api/headcover-studio/studio-sessions       the Designs list
  GET  /api/headcover-studio/studio-session/<no>   open it again on any device (+ /thumb, POST /ordered)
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
import html
import io
import json
import os
import re
import threading
import time

from flask import jsonify, request

# My Drive / Design (holds one folder per customer)
CUSTOMER_PARENT_ID = (
    os.environ.get("HEADCOVER_CUSTOMER_PARENT_ID") or "1ByURKxvYfdOvdlpCZRZVtB-ps15KYADR"
).strip()
# folders in Design that are not customers
NOT_CUSTOMERS = {"designtemplates", "presentationexports", "customershares", "studiosessions", "customart"}
CUSTOM_ART_FOLDER = "CustomArt"
NEEDLEPOINT_FOLDER = "StudioNeedlepoint"   # saved Needlepoint Studio packages (.jrneedlepoint.json)
MAX_ART_BYTES = 250 * 1024 * 1024   # a layered 300 dpi PSD can be big
MAX_ART_SIDE = 14000                # px; ~46 in at 300 dpi, bigger than any flat
ART_PREVIEW_SIDE = 2400
SESSIONS_FOLDER = "StudioSessions"
FIRST_DESIGN_NO = 1001


def design_no(value):
    """'D1042', 'd 1042' or '1042' -> 'D1042'; the early 6-digit numbers still work."""
    v = re.sub(r"\s+", "", str(value or "")).upper()
    if re.fullmatch(r"\d{6}", v):
        return v
    m = re.fullmatch(r"D?(\d{3,5})", v)
    return f"D{int(m.group(1))}" if m else ""


def draft_id(v):
    """A Studio session's own id (made in the browser: s + letters/digits, or n + a design number)."""
    v = str(v or "").strip()
    return v if re.fullmatch(r"[A-Za-z0-9_-]{3,60}", v) else ""


def _safe_name(name):
    return re.sub(r'[\\/:*?"<>|]+', " ", name or "").strip() or "Untitled"
MAX_SESSION_BYTES = 80 * 1024 * 1024
SHARES_FOLDER = "CustomerShares"
# Each sent design drawn on every product, for the Client Portal's product buttons. appProperties:
# jrPicFor (the session key), jrBatch (save time: only the newest batch counts), jrLetter, jrProduct, jrName, jrBase.
PICTURES_FOLDER = "StudioPictures"
DRAFTS_FOLDER = "StudioDrafts"   # every Studio session as it is being worked on, so it shows on every device (never in the Client Portal)
CRASH_FOLDER = "StudioCrashReports"   # tablet crash breadcrumbs, one small JSON per report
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


JR_LOGO_WHITE = "data:image/png;base64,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"

_WAIT_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>JR &amp; Co. Headcover Designs</title><meta http-equiv="refresh" content="15">
<style>body{{margin:0;font-family:-apple-system,Helvetica,Arial,sans-serif;background:#000;color:#fff;min-height:100vh;display:flex;
align-items:center;justify-content:center;text-align:center}}img{{width:96px;height:auto;margin-bottom:22px}}
p{{color:#bbb;font-size:15px;margin:10px 24px}}.dot{{display:inline-block;width:8px;height:8px;border-radius:50%;background:#fff;margin:14px 4px 0;
animation:b 1s infinite alternate}}.dot:nth-child(2){{animation-delay:.2s}}.dot:nth-child(3){{animation-delay:.4s}}@keyframes b{{to{{opacity:.15}}}}</style></head>
<body><div><img src="{logo}" alt="JR &amp; Co."><p>Your headcover designs are opening…</p><div><span class="dot"></span><span class="dot"></span><span class="dot"></span></div></div>
<script>(function(){{var t="{token}";function go(){{fetch(t+"/status",{{cache:"no-store"}}).then(function(r){{return r.json()}}).then(function(j){{
if(j&&j.ready){{location.replace(t+"/file")}}else{{setTimeout(go,1500)}}}}).catch(function(){{setTimeout(go,3000)}})}}go()}})()</script></body></html>"""


def convert_art(raw, filename=""):
    png, w, h, dpi, _ = convert_art_image(raw, filename)
    return png, w, h, dpi


def convert_art_image(raw, filename=""):
    """Custom art (PNG, JPG, PDF or PSD, already laid out on the cut pattern) -> (png_bytes, width, height, dpi).
    PSD: the saved composite image (no layers are touched); PDF: page 1 at 300 dpi."""
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None
    at = raw.find(b"%PDF-", 0, 4096)
    if at > 0:   # an Illustrator (.ai) file saved with PDF compatibility: the PDF inside it
        raw = raw[at:]
    head = raw[:8]
    dpi = 300
    if head.startswith(b"%!PS"):
        raise ValueError("That Illustrator file was saved without PDF compatibility. Save it again with Create PDF Compatible File ticked, or save it as a PDF.")
    if head.startswith(b"%PDF"):
        import fitz
        doc = fitz.open(stream=raw, filetype="pdf")
        if doc.page_count < 1:
            raise ValueError("That PDF has no pages.")
        page = doc[0]
        zoom = min(300 / 72, MAX_ART_SIDE / max(page.rect.width, page.rect.height, 1))
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        dpi = round(72 * zoom)
    elif head.startswith(b"\x89PNG") or head[:3] == b"\xff\xd8\xff" or head.startswith(b"8BPS"):
        try:
            im = Image.open(io.BytesIO(raw))
            im.load()
        except Exception as e:
            kind = "PSD" if head.startswith(b"8BPS") else "image"
            raise ValueError(f"Couldn't read that {kind}" + (" (save it with Maximize Compatibility on, or export a PNG)" if kind == "PSD" else "") + ".") from e
        d = im.info.get("dpi")
        if d and d[0] and float(d[0]) > 30:
            dpi = round(float(d[0]))
        if im.mode == "CMYK":
            im = im.convert("RGB")
        elif im.mode not in ("RGB", "RGBA"):
            im = im.convert("RGBA")
    else:
        raise ValueError("Use a PNG, JPG, PDF, AI or PSD file.")
    if max(im.size) > MAX_ART_SIDE:
        k = MAX_ART_SIDE / max(im.size)
        im = im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.LANCZOS)
        dpi = max(1, round(dpi * k))
    out = io.BytesIO()
    im.save(out, "PNG", dpi=(dpi, dpi), optimize=False, compress_level=1)   # fast: big art, Drive doesn't care about size
    return out.getvalue(), im.width, im.height, dpi, im   # the image is reused for the preview (no second decode)


def art_preview(png_bytes, side=ART_PREVIEW_SIDE, image=None):
    """Smaller PNG of the art for drawing the 3D proof (the full file is only for the production flat)."""
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None
    im = image
    if im is None:
        im = Image.open(io.BytesIO(png_bytes))
        im.load()
    if max(im.size) > side:
        k = side / max(im.size)
        im = im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.LANCZOS)
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


def share_wait_page(token):
    from html import escape
    return _WAIT_PAGE.format(logo=JR_LOGO_WHITE, token=escape(token))


PICTURE_HOOKS = []   # fn(drive_id, modified_digits, jpeg_bytes) after a portal picture is up (the portal warms its copy)
SAVED_AT = [0.0]   # when the Studio last sent something the Client Portal shows (studio_link reads it)


def studio_notes(raw) -> list:
    """The notes on a session's designs, as the Studio sends them: [{letter, design, text}]."""
    try:
        rows = json.loads(raw or "[]")
    except ValueError:
        return []
    out = []
    for r in rows if isinstance(rows, list) else []:
        text = str(r.get("text") or "").strip()[:2000] if isinstance(r, dict) else ""
        if text:
            out.append({"letter": str(r.get("letter") or "")[:4], "design": str(r.get("design") or "")[:160], "text": text})
    return out[:100]


def email_studio_notes(portal, number: str, club: str, notes: list) -> bool:
    """Reminds Justin (nobody else) of what he noted on a session's designs."""
    from portal import button, para
    if not portal.admin_email:
        return False
    esc = html.escape
    base = (os.environ.get("STUDIO_URL") or "https://machineschedule.netlify.app/headcover-studio").rstrip("/")
    link = f"{base}?design={number}"
    many = len(notes) > 1
    subject = f"To do for {club} ({number}): {len(notes)} design note{'s' if many else ''}"
    label = lambda n: " · ".join(x for x in (f"{number}-{n['letter']}" if n["letter"] else "", n["design"]) if x)
    inner = para(f"You left {'these notes' if many else 'this note'} on <b>{esc(club)}</b>'s designs. "
                 "The changes or extra designs still need to be added.")
    inner += "".join(f'<div style="margin:0 0 14px;padding:12px 14px;background:#f4f4f2;border-left:3px solid #000">'
                     f'<b>{esc(label(n))}</b><br>{esc(n["text"]).replace(chr(10), "<br>")}</div>' for n in notes)
    inner += button(link, "Open in the Studio") + para("When one is finished, tap Done on its note so it drops off this list.")
    text = "\n\n".join(f"{label(n)}\n{n['text']}" for n in notes)
    return bool(portal.mail(portal.admin_email, subject, "Design notes to finish", inner,
                            f"Notes to finish for {club}:\n\n{text}\n\n{link}"))


def register_routes(app, *, login_required, get_drive, send_cached_json, material_rows,
                    list_children, create_folder, upload_bytes, logger):
    """Wire the Headcover Studio routes into the Flask app (called once from server.py)."""
    import patch_files

    patch_files.register_routes(app, login_required=login_required, get_drive=get_drive, logger=logger)   # circle patch DXFs -> the order's folder
    import order_art
    order_art.register_routes(app, login_required=login_required, get_drive=get_drive, logger=logger)   # Illustrator originals -> the order's folder

    @app.after_request
    def _note_studio_save(resp):
        # a save, its customer copy or a portal picture just went up: the Client Portal reads Drive again on its next
        # visit instead of serving its five-minute-old listing, so the customer sees the change right away
        if request.method == "POST" and resp.status_code < 300 and request.path in (
                "/api/headcover-studio/design-picture", "/api/headcover-studio/studio-session", "/api/headcover-studio/share"):
            SAVED_AT[0] = time.time()
        return resp

    def _customer_folders(drive):
        return [{"id": f["id"], "name": f["name"]}
                for f in list_children(drive, CUSTOMER_PARENT_ID) if f.get("mimeType") == FOLDER_MIME]

    def _aka_key(club):   # Drive property marking a folder as this club's ("Cherokee Town & Country Club" -> CherokeeT&CC)
        return "jrAka" + hashlib.sha1(norm_name(club).encode()).hexdigest()[:12]

    def _match(drive, club, folders):
        """match_folder, but a folder picked for this club name once before counts as an exact match, so a club
        whose folder is named differently (CherokeeT&CC) doesn't ask on every save."""
        folder, candidates = match_folder(club, folders)
        if folder or not norm_name(club):
            return folder, candidates
        try:
            res = drive.files().list(q=f"appProperties has {{ key='{_aka_key(club)}' and value='1' }} and trashed = false",
                                     fields="files(id,name)", pageSize=5, supportsAllDrives=True, includeItemsFromAllDrives=True).execute()
            ids = {f["id"] for f in folders}
            hit = next((f for f in res.get("files") or [] if f["id"] in ids), None)
            if hit:
                return {"id": hit["id"], "name": hit["name"]}, []
        except Exception:   # pragma: no cover - Drive errors: ask as before
            logger.exception("[headcover-studio] folder lookup failed")
        return folder, candidates

    def _remember_folder(drive, club, folder_id):
        try:
            drive.files().update(fileId=folder_id, body={"appProperties": {_aka_key(club): "1"}}, supportsAllDrives=True).execute()
        except Exception:   # pragma: no cover - it just asks again next time
            logger.exception("[headcover-studio] couldn't remember the folder for %s", club)

    def _resolve_customer_folder(drive, club):
        """-> (folder, created, None) or (None, False, candidates) when the person must pick."""
        folders = _customer_folders(drive)
        folder_id = (request.form.get("folderId") or "").strip()
        if folder_id:
            folder = next((f for f in folders if f["id"] == folder_id), None)
            if not folder:
                raise ValueError("That folder isn't in Design any more.")
            if norm_name(folder["name"]) != norm_name(club):
                _remember_folder(drive, club, folder_id)   # next save of this club goes straight there
            return folder, False, None
        folder, candidates = _match(drive, club, folders)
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

    def _session_file(drive, number):
        q = f"appProperties has {{ key='jrDesignNo' and value='{number}' }} and trashed = false"
        res = drive.files().list(q=q, fields="files(id,name,appProperties,modifiedTime)", pageSize=1,
                                 supportsAllDrives=True, includeItemsFromAllDrives=True).execute()
        files = res.get("files") or []
        return files[0] if files else None

    def _thumb_file(drive, number):
        q = f"appProperties has {{ key='jrThumbFor' and value='{number}' }} and trashed = false"
        res = drive.files().list(q=q, fields="files(id)", pageSize=1, supportsAllDrives=True, includeItemsFromAllDrives=True).execute()
        files = res.get("files") or []
        return files[0] if files else None

    def _sessions_in_folder(drive):
        fid = _folder_id(drive, SESSIONS_FOLDER)
        out, token = [], None
        while True:
            res = drive.files().list(q=f"'{fid}' in parents and trashed = false", pageToken=token, pageSize=1000,
                                     fields="nextPageToken, files(id,name,modifiedTime,appProperties)",
                                     supportsAllDrives=True, includeItemsFromAllDrives=True).execute()
            out += [f for f in res.get("files") or [] if (f.get("appProperties") or {}).get("jrDesignNo")]
            token = res.get("nextPageToken")
            if not token:
                return fid, out

    @app.route("/api/headcover-studio/design-number", methods=["POST"])
    @login_required
    def headcover_studio_new_design_number():
        """Next design number in the series (D1001, D1002, …), claimed right away for this session."""
        key = (request.form.get("key") or "").strip()[:80]
        name = (request.form.get("name") or "").strip()[:120] or "Untitled"
        try:
            drive = get_drive()
            fid, files = _sessions_in_folder(drive)
            if key:   # this session already has one (asked twice): give the same number back
                mine = [f for f in files if (f.get("appProperties") or {}).get("jrSessionKey") == key]
                if mine:
                    return jsonify({"ok": True, "number": mine[0]["appProperties"]["jrDesignNo"]})
            used = [int(m.group(1)) for f in files for m in [re.match(r"^D(\d+)$", f["appProperties"]["jrDesignNo"])] if m]
            number = f"D{max(used + [FIRST_DESIGN_NO - 1]) + 1}"
            res = upload_bytes(io.BytesIO(b"{}"), f"{number} – {_safe_name(name)}.json", "application/json", fid)
            drive.files().update(fileId=res["id"], body={"appProperties": {"jrDesignNo": number, "jrSessionKey": key, "club": name,
                                                                           "count": "0", "locked": "0"}},
                                 supportsAllDrives=True).execute()
            return jsonify({"ok": True, "number": number})
        except Exception as e:   # pragma: no cover - Drive errors
            logger.exception("[headcover-studio] design number failed")
            return jsonify({"error": f"Drive error: {e}"}), 500

    @app.route("/api/headcover-studio/move-design", methods=["POST"])
    @login_required
    def headcover_studio_move_design():
        """A design saved under the wrong customer name ("Cherokee" for Cherokee Town & Country Club): its saved
        session and its customer copy take the right name, so it shows in the right portal account and reopens
        under that name in the Studio."""
        number = (request.form.get("number") or "").strip()[:20]
        club = (request.form.get("club") or "").strip()[:120]
        if not re.fullmatch(r"D\d+", number) or not club:
            return jsonify({"error": "Give a design number and the customer name."}), 400
        from googleapiclient.http import MediaIoBaseUpload
        try:
            drive = get_drive()
            fid, files = _sessions_in_folder(drive)
            mine = [f for f in files if (f.get("appProperties") or {}).get("jrDesignNo") == number]
            if not mine:
                return jsonify({"error": f"No saved session {number}."}), 404
            moved = []
            for f in mine:
                ap = dict(f.get("appProperties") or {}); old = ap.get("club", "")
                ap["club"] = club
                raw = _download(drive, f["id"])
                body = {"appProperties": ap, "name": f"{number} – {_safe_name(club)}.json"}
                media = None
                try:
                    data = json.loads(raw.decode("utf-8"))
                    if isinstance(data, dict) and "name" in data:
                        data["name"] = club
                        media = MediaIoBaseUpload(io.BytesIO(json.dumps(data).encode("utf-8")), mimetype="application/json")
                        token = (data.get("settings") or {}).get("shareToken")
                        if token:   # its customer copy
                            sid = _folder_id(drive, SHARES_FOLDER)
                            q = f"'{sid}' in parents and trashed = false and appProperties has {{ key='jrShare' and value='{token}' }}"
                            for sf in drive.files().list(q=q, fields="files(id,appProperties)", supportsAllDrives=True,
                                                         includeItemsFromAllDrives=True).execute().get("files") or []:
                                if (sf.get("appProperties") or {}).get("jrShare") == token:
                                    drive.files().update(fileId=sf["id"], body={"appProperties": {**sf["appProperties"], "club": club}},
                                                         supportsAllDrives=True).execute()
                except ValueError:
                    pass
                drive.files().update(fileId=f["id"], body=body, media_body=media, supportsAllDrives=True).execute()
                moved.append({"from": old, "to": club})
            SAVED_AT[0] = time.time()   # the portal reads it again
            return jsonify({"ok": True, "moved": moved})
        except Exception as e:   # pragma: no cover - Drive errors
            logger.exception("[headcover-studio] move design failed")
            return jsonify({"error": f"Drive error: {e}"}), 500

    @app.route("/api/headcover-studio/design-picture", methods=["POST"])
    @login_required
    def headcover_studio_design_picture():
        """One picture of a sent design on one product (small JPEG). The same session + letter + product is
        replaced in place, so a resend never piles up copies."""
        key = (request.form.get("key") or "").strip()
        letter = (request.form.get("letter") or "").strip()[:4]
        product = (request.form.get("product") or "").strip()[:60]
        batch = re.sub(r"[^0-9]", "", request.form.get("batch") or "")[:16]
        f = request.files.get("file")
        raw = f.read() if f else b""
        if not key or not product or not batch or raw[:3] != b"\xff\xd8\xff" or len(raw) > 1_500_000:
            return jsonify({"error": "Bad picture."}), 400
        props = {"jrPicFor": key, "jrBatch": batch, "jrLetter": letter, "jrProduct": product,
                 "jrName": (request.form.get("name") or "").strip()[:80], "jrBase": "1" if request.form.get("base") == "1" else "0",
                 "jrDesigns": re.sub(r"[^0-9]", "", request.form.get("designs") or "")[:4],   # designs in that save
                 "jrVer": re.sub(r"[^A-Za-z0-9.]", "", request.form.get("ver") or "")[:40]}   # Studio version that drew it
        all_ = re.sub(r"[^A-Z,]", "", request.form.get("all") or "")
        if all_ and len(all_) <= 110:   # every design in that save, drawn now or unchanged (Drive caps a property at 124 bytes)
            props["jrAll"] = all_
        only = ",".join(x.strip() for x in (request.form.get("only") or "").split(",") if x.strip())
        if only and len(only) <= 110:   # the products the club picked for this design: the portal shows it on these only
            props["jrOnly"] = only
        sig = re.sub(r"[^A-Za-z0-9.|:,+_-]", "", request.form.get("sig") or "")[:100]
        if sig:   # what the Studio drew this design from: an unchanged design isn't drawn and uploaded again
            props["jrSig"] = sig
        psig = re.sub(r"[^A-Za-z0-9]", "", request.form.get("psig") or "")[:40]
        if psig:   # what this one product's picture was drawn from: a save redraws only the products that changed
            props["jrPsig"] = psig
        if request.form.get("custom") in ("0", "1"):   # custom art goes on any product; a studio design only where it was drawn
            props["jrCustom"] = request.form.get("custom")
        try:
            from googleapiclient.http import MediaIoBaseUpload
            drive = get_drive()
            esc = lambda v: v.replace("\\", "\\\\").replace("'", "\\'")
            q = (f"appProperties has {{ key='jrPicFor' and value='{esc(key)}' }} and "
                 f"appProperties has {{ key='jrLetter' and value='{esc(letter)}' }} and "
                 f"appProperties has {{ key='jrProduct' and value='{esc(product)}' }} and trashed = false")
            old = (drive.files().list(q=q, fields="files(id)", pageSize=1, supportsAllDrives=True,
                                      includeItemsFromAllDrives=True).execute().get("files") or [])
            if old:
                up = drive.files().update(fileId=old[0]["id"], body={"appProperties": props}, fields="id,modifiedTime",
                                          media_body=MediaIoBaseUpload(io.BytesIO(raw), mimetype="image/jpeg"),
                                          supportsAllDrives=True).execute()
            else:
                res = upload_bytes(io.BytesIO(raw), f"{_safe_name(product)} {letter} – {key[:8]}.jpg", "image/jpeg",
                                   _folder_id(drive, PICTURES_FOLDER))
                up = drive.files().update(fileId=res["id"], body={"appProperties": props}, fields="id,modifiedTime",
                                          supportsAllDrives=True).execute()
            if PICTURE_HOOKS and up.get("id"):   # off the request: the Studio's next picture goes up right away
                mt = re.sub(r"[^0-9]", "", up.get("modifiedTime") or "")[:14]
                for fn in PICTURE_HOOKS:
                    threading.Thread(target=fn, args=(up["id"], mt, raw), daemon=True).start()
            return jsonify({"ok": True})
        except Exception as e:   # pragma: no cover - Drive errors
            logger.exception("[headcover-studio] design picture failed")
            return jsonify({"error": f"Drive error: {e}"}), 500

    @app.route("/api/headcover-studio/order-flat/<file_id>", methods=["GET"])
    @login_required
    def headcover_studio_order_flat(file_id):
        """An order's picture from Production Orders (the flat layout), small, for turning into a 3D picture."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{10,80}", file_id or ""):
            return jsonify({"error": "Bad file id."}), 400
        try:
            drive = get_drive()
            # Drive's own 1600px copy: no resizing here, so this server stays free for everyone else
            meta = drive.files().get(fileId=file_id, fields="thumbnailLink,mimeType", supportsAllDrives=True).execute()
            link = meta.get("thumbnailLink")
            if link:
                sized = re.sub(r"=s\d+$", "=s1600", link) if re.search(r"=s\d+$", link) else link + "=s1600"
                resp, content = drive._http.request(sized)
                if int(resp.status) == 200 and content:
                    return app.response_class(content, mimetype=resp.get("content-type", "image/jpeg"),
                                              headers={"Cache-Control": "private, max-age=3600"})
            png = art_preview(_download(drive, file_id))
        except Exception:   # pragma: no cover - Drive errors
            logger.exception("[headcover-studio] order flat get failed")
            return jsonify({"error": "That picture couldn't be loaded from Drive."}), 502
        return app.response_class(png, mimetype="image/png", headers={"Cache-Control": "private, max-age=3600"})

    @app.route("/api/headcover-studio/order-picture", methods=["POST"])
    @login_required
    def headcover_studio_order_picture():
        """The 3D picture of a past order (made in the Studio from its flat), for the Client Portal.
        appProperties jrOrder3d = the order number; a redo replaces it in place."""
        number = re.sub(r"[^0-9A-Za-z-]", "", request.form.get("number") or "")[:20]
        f = request.files.get("file")
        raw = f.read() if f else b""
        if not number or raw[:3] != b"\xff\xd8\xff" or len(raw) > 1_500_000:
            return jsonify({"error": "Bad picture."}), 400
        try:
            from googleapiclient.http import MediaIoBaseUpload
            drive = get_drive()
            q = f"appProperties has {{ key='jrOrder3d' and value='{number}' }} and trashed = false"
            old = (drive.files().list(q=q, fields="files(id)", pageSize=1, supportsAllDrives=True,
                                      includeItemsFromAllDrives=True).execute().get("files") or [])
            if old:
                fid = old[0]["id"]
                drive.files().update(fileId=fid, media_body=MediaIoBaseUpload(io.BytesIO(raw), mimetype="image/jpeg"),
                                     supportsAllDrives=True).execute()
            else:
                res = upload_bytes(io.BytesIO(raw), f"Order {number} 3D.jpg", "image/jpeg", _folder_id(drive, PICTURES_FOLDER))
                fid = res["id"]
                drive.files().update(fileId=fid, body={"appProperties": {"jrOrder3d": number}}, supportsAllDrives=True).execute()
            # let the Client Portal show it right away instead of at its next Drive listing
            portal = app.extensions.get("jrco_portal")
            if portal is not None and getattr(portal, "studio", None) is not None and hasattr(portal.studio, "_order3d"):
                portal.studio._order3d[number] = fid
            return jsonify({"ok": True})
        except Exception as e:   # pragma: no cover - Drive errors
            logger.exception("[headcover-studio] order picture failed")
            return jsonify({"error": f"Drive error: {e}"}), 500

    @app.route("/api/headcover-studio/studio-session", methods=["POST"])
    @login_required
    def headcover_studio_put_session():
        """Body: number, key (the session's own id), name, count, locked, data (JSON file: designs, settings,
        logo/course as data URLs), thumb (small JPEG). The same number is updated by the same session; another
        session using a taken number gets 409."""
        number = design_no(request.form.get("number"))
        key = (request.form.get("key") or "").strip()[:80]
        name = (request.form.get("name") or "").strip()[:120] or "Untitled"
        up = request.files.get("data")   # sent as a file: logo + course photo make it too big for a form field
        data = up.read().decode("utf-8", "replace") if up else (request.form.get("data") or "")
        if not number:
            return jsonify({"error": "Bad design number."}), 400
        if not data or len(data) > MAX_SESSION_BYTES:
            return jsonify({"error": "Session missing or too big."}), 400
        try:
            json.loads(data)
        except ValueError:
            return jsonify({"error": "Bad session data."}), 400
        try:
            from googleapiclient.http import MediaIoBaseUpload
            drive = get_drive()
            old = _session_file(drive, number)
            fname = f"{number} – {_safe_name(name)}.json"
            keep = {k: v for k, v in ((old or {}).get("appProperties") or {}).items() if k.startswith("ord_")}   # orders stay
            props = {**keep, "jrDesignNo": number, "jrSessionKey": key, "club": name,
                     "count": str(int(request.form.get("count") or 0)), "locked": str(int(request.form.get("locked") or 0))}
            # the session's sales rep (a new customer's rep is picked in the Studio) and the rep's design request it answers
            rep = (request.form.get("rep") or "").strip()[:80]
            req_id = re.sub(r"[^A-Za-z0-9-]", "", request.form.get("request") or "")[:60]
            old_ap = (old or {}).get("appProperties") or {}
            if rep or old_ap.get("jrRep"):
                props["jrRep"] = rep if "rep" in request.form else old_ap.get("jrRep", "")
            if req_id or old_ap.get("jrRequest"):
                props["jrRequest"] = req_id or old_ap.get("jrRequest", "")
            if old:
                if key and (old.get("appProperties") or {}).get("jrSessionKey") not in ("", None, key):
                    return jsonify({"error": "That design number is taken.", "taken": True}), 409
                drive.files().update(fileId=old["id"], body={"name": fname, "appProperties": props},
                                     media_body=MediaIoBaseUpload(io.BytesIO(data.encode("utf-8")), mimetype="application/json"),
                                     supportsAllDrives=True).execute()
            else:
                res = upload_bytes(io.BytesIO(data.encode("utf-8")), fname, "application/json", _folder_id(drive, SESSIONS_FOLDER),
                                   resumable=len(data) > 5 * 1024 * 1024)
                drive.files().update(fileId=res["id"], body={"appProperties": props}, supportsAllDrives=True).execute()
            th = request.files.get("thumb")
            raw = th.read() if th else b""
            if raw[:3] == b"\xff\xd8\xff" and len(raw) < 400_000:   # the picture on the Designs list
                old_t = _thumb_file(drive, number)
                if old_t:
                    drive.files().update(fileId=old_t["id"], media_body=MediaIoBaseUpload(io.BytesIO(raw), mimetype="image/jpeg"),
                                         supportsAllDrives=True).execute()
                else:
                    r = upload_bytes(io.BytesIO(raw), f"{number} – thumb.jpg", "image/jpeg", _folder_id(drive, SESSIONS_FOLDER))
                    drive.files().update(fileId=r["id"], body={"appProperties": {"jrThumbFor": number}}, supportsAllDrives=True).execute()
            portal = app.extensions.get("jrco_portal")
            if portal:   # a new version is saved: its change requests leave the Client Portal inbox
                try:
                    portal.design_saved(number)
                except Exception:
                    logger.exception("[headcover-studio] clearing requests for %s failed", number)
                if getattr(portal, "reps", None) and (props.get("jrRep") or props.get("jrRequest")):
                    try:   # the rep goes on the club; a rep's design request becomes this design
                        portal.reps.studio_saved(name, props.get("jrRep", ""), number, props.get("jrRequest", ""))
                    except Exception:
                        logger.exception("[headcover-studio] putting the rep on %s failed", name)
            out = {"ok": True, "number": number}
            notes = studio_notes(request.form.get("notes"))
            if notes:   # Justin's own notes on designs: emailed when they're new or changed, not on every save
                sig = hashlib.sha256(json.dumps(notes).encode("utf-8")).hexdigest()[:16]
                if old_ap.get("jrNotes") != sig:
                    sent = False
                    try:
                        sent = bool(portal) and email_studio_notes(portal, number, name, notes)
                        if sent:
                            f = _session_file(drive, number)
                            drive.files().update(fileId=f["id"], body={"appProperties": {"jrNotes": sig}}, supportsAllDrives=True).execute()
                    except Exception:
                        logger.exception("[headcover-studio] notes email for %s failed", number)
                    out["notesEmail"] = "sent" if sent else "failed"
            return jsonify(out)
        except Exception as e:   # pragma: no cover - Drive errors
            logger.exception("[headcover-studio] session save failed")
            return jsonify({"error": f"Drive error: {e}"}), 500

    @app.route("/api/headcover-studio/studio-sessions", methods=["GET"])
    @login_required
    def headcover_studio_list_sessions():
        """The Designs list: every saved design project, newest first."""
        try:
            _, files = _sessions_in_folder(get_drive())
        except Exception as e:   # pragma: no cover - Drive errors
            logger.exception("[headcover-studio] session list failed")
            return jsonify({"error": f"Drive error: {e}"}), 500
        rows = []
        for f in files:
            ap = f.get("appProperties") or {}
            if ap.get("count") == "0" and not any(k.startswith("ord_") for k in ap):
                continue   # a number that was claimed but never saved
            rows.append({"number": ap.get("jrDesignNo"), "club": ap.get("club", ""), "updated": f.get("modifiedTime", ""),
                         "count": int(ap.get("count") or 0), "locked": int(ap.get("locked") or 0),
                         "orders": {k[4:]: v for k, v in ap.items() if k.startswith("ord_")}})
        rows.sort(key=lambda r: r["updated"], reverse=True)
        return jsonify({"sessions": rows})

    def _download(drive, fid):
        from googleapiclient.http import MediaIoBaseDownload
        buf = io.BytesIO()
        dl = MediaIoBaseDownload(buf, drive.files().get_media(fileId=fid, supportsAllDrives=True))
        done = False
        while not done:
            _, done = dl.next_chunk()
        return buf.getvalue()

    @app.route("/api/headcover-studio/studio-session/<number>", methods=["GET"])
    @login_required
    def headcover_studio_get_session(number):
        number = design_no(number)
        if not number:
            return jsonify({"error": "That isn't a design number (they look like D1042)."}), 400
        try:
            drive = get_drive()
            f = _session_file(drive, number)
            if not f or (f.get("appProperties") or {}).get("count") == "0":
                return jsonify({"error": f"Nothing saved under {number} yet."}), 404
            data = json.loads(_download(drive, f["id"]).decode("utf-8"))
            data["number"] = number
            data["orders"] = {k[4:]: v for k, v in (f.get("appProperties") or {}).items() if k.startswith("ord_")}
            return jsonify(data), 200, {"Cache-Control": "no-store"}
        except Exception as e:   # pragma: no cover - Drive errors
            logger.exception("[headcover-studio] session open failed")
            return jsonify({"error": f"Drive error: {e}"}), 500

    @app.route("/api/headcover-studio/presentation-pdf/<number>", methods=["GET"])
    @login_required
    def headcover_studio_presentation_pdf(number):
        """The newest presentation PDF saved for a design number, for the order form (Start orders on an approval).
        PDFs saved from now on carry the number; older ones are found by reading the newest few in the club's folder."""
        number = design_no(number)
        if not number:
            return jsonify({"error": "That isn't a design number."}), 400
        club = (request.args.get("club") or "").strip()
        try:
            from jrco_presentation import read_jrco_manifest
            drive = get_drive()
            q = f"appProperties has {{ key='jrPdfFor' and value='{number}' }} and trashed = false"
            hits = (drive.files().list(q=q, fields="files(id,name,createdTime)", orderBy="createdTime desc", pageSize=1,
                                       supportsAllDrives=True, includeItemsFromAllDrives=True).execute().get("files") or [])
            found = None
            if hits:
                found = (hits[0], _download(drive, hits[0]["id"]))
            elif club:
                folder, _ = match_folder(club, _customer_folders(drive))
                if folder:
                    q2 = f"'{folder['id']}' in parents and mimeType = 'application/pdf' and trashed = false"
                    pdfs = (drive.files().list(q=q2, fields="files(id,name,createdTime)", orderBy="createdTime desc", pageSize=10,
                                               supportsAllDrives=True, includeItemsFromAllDrives=True).execute().get("files") or [])
                    for f in pdfs:
                        raw = _download(drive, f["id"])
                        try:
                            m = read_jrco_manifest(raw)
                        except Exception:
                            continue
                        if str(m.get("designNumber") or "") == number:
                            found = (f, raw)
                            try:   # tag it, so next time it's found straight away
                                drive.files().update(fileId=f["id"], body={"appProperties": {"jrPdfFor": number}}, supportsAllDrives=True).execute()
                            except Exception:
                                pass
                            break
            if not found:
                return jsonify({"error": f"Couldn't find the presentation PDF for {number}. Drop it in by hand."}), 404
            f, raw = found
            return app.response_class(raw, mimetype="application/pdf",
                                      headers={"X-File-Name": re.sub(r"[^A-Za-z0-9 .()&_-]", "", f.get("name") or f"{number}.pdf") or f"{number}.pdf",
                                               "Access-Control-Expose-Headers": "X-File-Name", "Cache-Control": "no-store"})
        except Exception as e:   # pragma: no cover - Drive errors
            logger.exception("[headcover-studio] presentation pdf failed")
            return jsonify({"error": f"Drive error: {e}"}), 500

    @app.route("/api/headcover-studio/picture-sigs/<key>", methods=["GET"])
    @login_required
    def headcover_studio_picture_sigs(key):
        """Per design letter, what its portal pictures were drawn from (newest), so a save from any computer only
        draws and uploads the designs that changed."""
        key = (key or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{6,80}", key):
            return jsonify({"sigs": {}})
        try:
            drive = get_drive()
            q = f"appProperties has {{ key='jrPicFor' and value='{key}' }} and trashed = false"
            best, pics, only, token = {}, {}, {}, None
            while True:
                res = drive.files().list(q=q, fields="nextPageToken, files(appProperties)", pageSize=1000, pageToken=token,
                                         supportsAllDrives=True, includeItemsFromAllDrives=True).execute()
                for f in res.get("files") or []:
                    ap = f.get("appProperties") or {}
                    letter, sig, batch = ap.get("jrLetter", ""), ap.get("jrSig", ""), ap.get("jrBatch", "")
                    if letter and sig and batch >= best.get(letter, ("", ""))[0]:
                        best[letter] = (batch, sig)
                    # per product: the picture the portal shows (newest), what it was drawn from, and the products the
                    # newest save of that design was limited to
                    pk = f"{letter}|{ap.get('jrProduct', '')}"
                    if letter and batch >= pics.get(pk, ("",))[0]:
                        pics[pk] = (batch, ap.get("jrPsig", ""))
                    if letter and batch >= only.get(letter, ("",))[0]:
                        only[letter] = (batch, ap.get("jrOnly", ""))
                token = res.get("nextPageToken")
                if not token:
                    break
            return jsonify({"sigs": {k: v[1] for k, v in best.items()}, "pics": {k: v[1] for k, v in pics.items()},
                            "only": {k: v[1] for k, v in only.items()}})
        except Exception:   # pragma: no cover - Drive errors: the Studio falls back to this browser's list
            logger.exception("[headcover-studio] picture sigs failed")
            return jsonify({"sigs": {}})

    @app.route("/api/headcover-studio/studio-session/<number>/thumb", methods=["GET"])
    @login_required
    def headcover_studio_session_thumb(number):
        number = design_no(number)
        try:
            drive = get_drive()
            t = _thumb_file(drive, number) if number else None
            if not t:
                return app.response_class("", status=404)
            return app.response_class(_download(drive, t["id"]), mimetype="image/jpeg", headers={"Cache-Control": "private, max-age=300"})
        except Exception:   # pragma: no cover
            return app.response_class("", status=404)

    # ---- drafts: every session as it's being worked on, kept in StudioDrafts so the Sessions list is the same on
    # every device. Separate from StudioSessions (saved designs), so a draft never reaches a club's Client Portal.
    def _draft_files(drive, did=None, thumbs=False):
        fid = _folder_id(drive, DRAFTS_FOLDER)
        key = "jrDraftThumb" if thumbs else "jrDraftId"
        q = f"'{fid}' in parents and trashed = false"
        if did:
            q += f" and appProperties has {{ key='{key}' and value='{did}' }}"
        out, token = [], None
        while True:
            res = drive.files().list(q=q, pageToken=token, pageSize=1000, fields="nextPageToken, files(id,name,modifiedTime,appProperties)",
                                     supportsAllDrives=True, includeItemsFromAllDrives=True).execute()
            out += [f for f in res.get("files") or [] if (f.get("appProperties") or {}).get(key) and (not did or f["appProperties"][key] == did)]
            token = res.get("nextPageToken")
            if not token:
                return fid, out

    @app.route("/api/headcover-studio/drafts", methods=["GET"])
    @login_required
    def headcover_studio_list_drafts():
        """The Sessions list on every device: each session's name, counts and when it last changed (newest first)."""
        try:
            _, files = _draft_files(get_drive())
        except Exception as e:   # pragma: no cover - Drive errors: the Studio shows this browser's list
            logger.exception("[headcover-studio] draft list failed")
            return jsonify({"error": f"Drive error: {e}"}), 500
        rows = []
        for f in files:
            ap = f.get("appProperties") or {}
            rows.append({"id": ap.get("jrDraftId"), "name": ap.get("club") or "Untitled session",
                         "updated": int(ap.get("upd") or 0), "count": int(ap.get("count") or 0), "locked": int(ap.get("locked") or 0),
                         "designNo": ap.get("designNo") or None})
        rows.sort(key=lambda r: r["updated"], reverse=True)
        return jsonify({"drafts": rows}), 200, {"Cache-Control": "no-store"}

    @app.route("/api/headcover-studio/draft", methods=["POST"])
    @login_required
    def headcover_studio_put_draft():
        """Body: id, name, updated (ms), count, locked, designNo, data (JSON file, same shape as a saved session), thumb (JPEG).
        An older copy never replaces a newer one (two devices on the same session)."""
        did = draft_id(request.form.get("id"))
        up = request.files.get("data")
        data = up.read().decode("utf-8", "replace") if up else ""
        if not did:
            return jsonify({"error": "Bad session id."}), 400
        if not data or len(data) > MAX_SESSION_BYTES:
            return jsonify({"error": "Session missing or too big."}), 400
        try:
            json.loads(data)
        except ValueError:
            return jsonify({"error": "Bad session data."}), 400
        try:
            upd = int(request.form.get("updated") or 0)
        except ValueError:
            upd = 0
        name = (request.form.get("name") or "").strip()[:120] or "Untitled session"
        props = {"jrDraftId": did, "club": name, "upd": str(upd), "count": str(int(request.form.get("count") or 0)),
                 "locked": str(int(request.form.get("locked") or 0)), "designNo": design_no(request.form.get("designNo")) or ""}
        try:
            from googleapiclient.http import MediaIoBaseUpload
            drive = get_drive()
            fid, files = _draft_files(drive, did)
            old = files[0] if files else None
            if old and int((old.get("appProperties") or {}).get("upd") or 0) > upd:
                return jsonify({"ok": True, "stale": True})   # another device saved a newer copy
            fname = f"{_safe_name(name)} – {did}.json"
            media = MediaIoBaseUpload(io.BytesIO(data.encode("utf-8")), mimetype="application/json", resumable=len(data) > 5 * 1024 * 1024)
            if old:
                drive.files().update(fileId=old["id"], body={"name": fname, "appProperties": props}, media_body=media, supportsAllDrives=True).execute()
            else:
                res = upload_bytes(io.BytesIO(data.encode("utf-8")), fname, "application/json", fid, resumable=len(data) > 5 * 1024 * 1024)
                drive.files().update(fileId=res["id"], body={"appProperties": props}, supportsAllDrives=True).execute()
            th = request.files.get("thumb")
            raw = th.read() if th else b""
            if raw[:3] == b"\xff\xd8\xff" and len(raw) < 400_000:
                _, ts = _draft_files(drive, did, thumbs=True)
                if ts:
                    drive.files().update(fileId=ts[0]["id"], media_body=MediaIoBaseUpload(io.BytesIO(raw), mimetype="image/jpeg"), supportsAllDrives=True).execute()
                else:
                    r = upload_bytes(io.BytesIO(raw), f"{did} – thumb.jpg", "image/jpeg", fid)
                    drive.files().update(fileId=r["id"], body={"appProperties": {"jrDraftThumb": did}}, supportsAllDrives=True).execute()
            return jsonify({"ok": True})
        except Exception as e:   # pragma: no cover - Drive errors: the browser keeps its copy and sends it again
            logger.exception("[headcover-studio] draft save failed")
            return jsonify({"error": f"Drive error: {e}"}), 500

    @app.route("/api/headcover-studio/draft/<did>", methods=["GET", "DELETE"])
    @login_required
    def headcover_studio_draft(did):
        did = draft_id(did)
        if not did:
            return jsonify({"error": "Bad session id."}), 400
        try:
            drive = get_drive()
            _, files = _draft_files(drive, did)
            if request.method == "DELETE":   # deleted on one device: gone from the list everywhere (saved designs stay)
                _, ts = _draft_files(drive, did, thumbs=True)
                for f in files + ts:
                    drive.files().update(fileId=f["id"], body={"trashed": True}, supportsAllDrives=True).execute()
                return jsonify({"ok": True})
            if not files:
                return jsonify({"error": "That session isn't saved online."}), 404
            data = json.loads(_download(drive, files[0]["id"]).decode("utf-8"))
            data["updated"] = int((files[0].get("appProperties") or {}).get("upd") or 0)
            return jsonify(data), 200, {"Cache-Control": "no-store"}
        except Exception as e:   # pragma: no cover - Drive errors
            logger.exception("[headcover-studio] draft %s failed", request.method)
            return jsonify({"error": f"Drive error: {e}"}), 500

    @app.route("/api/headcover-studio/draft/<did>/thumb", methods=["GET"])
    @login_required
    def headcover_studio_draft_thumb(did):
        did = draft_id(did)
        try:
            drive = get_drive()
            _, ts = _draft_files(drive, did, thumbs=True) if did else (None, [])
            if not ts:
                return app.response_class("", status=404)
            return app.response_class(_download(drive, ts[0]["id"]), mimetype="image/jpeg", headers={"Cache-Control": "private, max-age=60"})
        except Exception:   # pragma: no cover
            return app.response_class("", status=404)

    @app.route("/api/headcover-studio/studio-session/<number>/ordered", methods=["POST"])
    @login_required
    def headcover_studio_session_ordered(number):
        """A design (by its letter) became an order: kept on the design record only; orders aren't touched."""
        number = design_no(number)
        letter = (request.form.get("letter") or (request.get_json(silent=True) or {}).get("letter") or "").strip().upper()
        order = (request.form.get("order") or (request.get_json(silent=True) or {}).get("order") or "").strip()[:40]
        if not number or not re.fullmatch(r"[A-Z]{1,3}", letter) or not order:
            return jsonify({"error": "Need a design number, a design letter and an order number."}), 400
        try:
            drive = get_drive()
            f = _session_file(drive, number)
            if not f:
                return jsonify({"error": f"No design {number}."}), 404
            drive.files().update(fileId=f["id"], body={"appProperties": {f"ord_{letter}": order}}, supportsAllDrives=True).execute()
            return jsonify({"ok": True})
        except Exception as e:   # pragma: no cover - Drive errors
            logger.exception("[headcover-studio] mark ordered failed")
            return jsonify({"error": f"Drive error: {e}"}), 500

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
            portal = app.extensions.get("jrco_portal")
            if portal and club:   # the company is ready in the Client Portal as soon as its designs are
                try:
                    portal.studio_company_sent(club)
                except Exception:
                    logger.exception("[headcover-studio] adding %s to the portal failed", club)
            return jsonify({"ok": True, "pages": len(pages)})
        except Exception as e:   # pragma: no cover - Drive errors
            logger.exception("[headcover-studio] share failed")
            return jsonify({"error": f"Drive error: {e}"}), 500

    @app.route("/share/<token>", methods=["GET"])
    def headcover_studio_share_page(token):
        """The QR code link: straight to the PDF; if the tablet is still sending it, a short wait that opens it."""
        if not SHARE_TOKEN.match(token or ""):
            return app.response_class("Not found", status=404)
        try:
            ready = bool(_share_file(get_drive(), token))
        except Exception:   # pragma: no cover
            logger.exception("[headcover-studio] share lookup failed")
            ready = False
        if ready:
            return app.response_class("", status=302, headers={"Location": f"{token}/file", "Cache-Control": "no-store"})
        return app.response_class(share_wait_page(token), mimetype="text/html",
                                  headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})

    @app.route("/share/<token>/status", methods=["GET"])
    def headcover_studio_share_status(token):
        if not SHARE_TOKEN.match(token or ""):
            return jsonify({"ready": False}), 404
        try:
            ready = bool(_share_file(get_drive(), token))
        except Exception:   # pragma: no cover
            ready = False
        return jsonify({"ready": ready}), 200, {"Cache-Control": "no-store"}

    @app.route("/share/<token>/file", methods=["GET"])
    def headcover_studio_share_file(token):
        if not SHARE_TOKEN.match(token or ""):
            return app.response_class("Not found", status=404)
        try:
            from googleapiclient.http import MediaIoBaseDownload
            drive = get_drive()
            f = _share_file(drive, token)
            if not f:
                return app.response_class(share_wait_page(token), mimetype="text/html", headers={"Cache-Control": "no-store"})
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

    # ---- custom art: a finished layout (course drawing, hole map, mascot) uploaded as PNG / JPG / PDF / PSD ----
    def _download(drive, file_id):
        from googleapiclient.http import MediaIoBaseDownload
        buf = io.BytesIO()
        dl = MediaIoBaseDownload(buf, drive.files().get_media(fileId=file_id, supportsAllDrives=True))
        done = False
        while not done:
            _, done = dl.next_chunk()
        return buf.getvalue()

    @app.route("/api/headcover-studio/custom-art", methods=["POST"])
    @login_required
    def headcover_studio_custom_art_upload():
        up = request.files.get("file")
        raw = up.read() if up else b""
        if not raw:
            return jsonify({"error": "No file was sent."}), 400
        if len(raw) > MAX_ART_BYTES:
            return jsonify({"error": "That file is over 250 MB. Export a PNG or PDF of the layout instead."}), 400
        src = (up.filename or "art").strip()
        try:
            png, w, h, dpi, art_im = convert_art_image(raw, src)
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        except Exception as e:   # pragma: no cover - odd files
            logger.exception("[headcover-studio] custom art convert failed")
            return jsonify({"error": f"Couldn't read that file: {e}"}), 400
        club = (request.form.get("club") or "").strip()[:120]
        base = re.sub(r"\.[A-Za-z0-9]{2,4}$", "", _safe_name(src))[:80]
        name = f"{_safe_name(club) + ' - ' if club else ''}{base}.png"
        try:
            drive = get_drive()
            res = upload_bytes(io.BytesIO(png), name, "image/png", _folder_id(drive, CUSTOM_ART_FOLDER), resumable=len(png) > 5 * 1024 * 1024)
            drive.files().update(fileId=res["id"], body={"appProperties": {"jrCustomArt": "1", "dpi": str(dpi), "club": club},
                                                      "description": f"Headcover Studio custom art (from {src})"},
                                 supportsAllDrives=True).execute()
        except Exception as e:   # pragma: no cover - Drive errors
            logger.exception("[headcover-studio] custom art upload failed")
            return jsonify({"error": f"Drive error: {e}"}), 500
        import base64
        prev = art_preview(png, image=art_im)
        art_im = None
        return jsonify({"ok": True, "fileId": res["id"], "width": w, "height": h, "dpi": dpi, "name": src,
                        "preview": "data:image/png;base64," + base64.b64encode(prev).decode("ascii")})

    @app.route("/api/headcover-studio/needlepoint-package", methods=["POST"])
    @login_required
    def headcover_studio_np_package():
        """A Needlepoint Studio save (.jrneedlepoint.json) kept whole in Drive, so the design can be reopened and its
        vendor chart (order.gridViewPdf) sent with the order."""
        up = request.files.get("file")
        raw = up.read() if up else b""
        try:
            pkg = json.loads(raw.decode("utf-8"))
        except Exception:
            return jsonify({"error": "That isn't a Needlepoint Studio file."}), 400
        if pkg.get("kind") != "jr-needlepoint-studio-package":
            return jsonify({"error": "That isn't a Needlepoint Studio file (kind should be jr-needlepoint-studio-package)."}), 400
        if not (pkg.get("order") or {}).get("customerViewPng"):
            return jsonify({"error": "That file has no order in it yet. Use File → Save in Needlepoint Studio, then upload it."}), 400
        name = _safe_name((up.filename or "needlepoint.jrneedlepoint.json").strip())[:120]
        try:
            drive = get_drive()
            res = upload_bytes(io.BytesIO(raw), name, "application/json", _folder_id(drive, NEEDLEPOINT_FOLDER), resumable=len(raw) > 5 * 1024 * 1024)
            drive.files().update(fileId=res["id"], body={"appProperties": {"jrNeedlepoint": "1"}}, supportsAllDrives=True).execute()
        except Exception as e:   # pragma: no cover - Drive errors
            logger.exception("[headcover-studio] needlepoint package upload failed")
            return jsonify({"error": f"Drive error: {e}"}), 500
        return jsonify({"ok": True, "fileId": res["id"]})

    @app.route("/api/headcover-studio/needlepoint-package/<file_id>/<what>", methods=["GET"])
    @login_required
    def headcover_studio_np_package_get(file_id, what):
        """what = chart (the vendor grid PDF) or package (the whole .jrneedlepoint.json, to reopen it)."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{10,80}", file_id or "") or what not in ("chart", "package"):
            return jsonify({"error": "Bad request."}), 400
        try:
            drive = get_drive()
            meta = drive.files().get(fileId=file_id, fields="id,name,appProperties", supportsAllDrives=True).execute()
            if (meta.get("appProperties") or {}).get("jrNeedlepoint") != "1":
                return jsonify({"error": "Not a needlepoint package."}), 404
            raw = _download(drive, file_id)
        except Exception:   # pragma: no cover
            logger.exception("[headcover-studio] needlepoint package get failed")
            return jsonify({"error": "That file couldn't be loaded from Drive."}), 502
        if what == "package":
            return app.response_class(raw, mimetype="application/json",
                                      headers={"Content-Disposition": f'attachment; filename="{meta.get("name") or "design.jrneedlepoint.json"}"'})
        import base64
        url = ((json.loads(raw.decode("utf-8")).get("order") or {}).get("gridViewPdf") or "")
        if "," not in url:
            return jsonify({"error": "That design has no vendor chart."}), 404
        pdf = base64.b64decode(url.split(",", 1)[1])
        base = re.sub(r"\.jrneedlepoint\.json$|\.json$", "", meta.get("name") or "design")
        return app.response_class(pdf, mimetype="application/pdf",
                                  headers={"Content-Disposition": f'attachment; filename="{base} grid.pdf"'})

    @app.route("/api/headcover-studio/pdf-pages", methods=["POST"])
    @login_required
    def headcover_studio_pdf_pages():
        """A PDF of several designs (a page of needlepoint belts each): every page as its own picture, so each becomes
        its own design in the Studio. Up to 60 pages, at most 4000 px on a side (the proof page, not a print file).
        Illustrator (.ai) files are read the same way (they carry a PDF inside when saved with PDF compatibility).
        logo=1: just the first page, on a clear background, cut down to the artwork (a club logo sent as a PDF / AI)."""
        up = request.files.get("file")
        raw = up.read() if up else b""
        logo = request.form.get("logo") == "1"
        name = (up.filename if up else "") or ""
        if not raw.startswith(b"%PDF"):
            at = raw.find(b"%PDF-", 0, 4096)   # some Illustrator files start with a short header before the PDF
            if at > 0:
                raw = raw[at:]
            elif raw.startswith(b"%!PS") or name.lower().endswith((".ai", ".eps")):
                return jsonify({"error": "That Illustrator file was saved without PDF compatibility, so it can't be read. "
                                         "Save it again with Create PDF Compatible File ticked, or save it as a PDF."}), 400
            else:
                return jsonify({"error": "That isn't a PDF or Illustrator file."}), 400
        if len(raw) > MAX_ART_BYTES:
            return jsonify({"error": "That PDF is over 250 MB."}), 400
        import base64
        import fitz
        from PIL import Image
        try:
            doc = fitz.open(stream=raw, filetype="pdf")
            pages = []
            for i in range(min(doc.page_count, 1 if logo else 60)):
                pg = doc[i]
                zoom = min(200 / 72, 4000 / max(pg.rect.width, pg.rect.height, 1))
                if logo:   # a logo: clear background, trimmed to the artwork with a small margin
                    zoom = min(1600 / max(pg.rect.width, pg.rect.height, 1), 12)
                    pix = pg.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=True)
                    im = Image.frombytes("RGBA", (pix.width, pix.height), pix.samples)
                    box = im.getchannel("A").point(lambda a: 255 if a > 8 else 0).getbbox()
                    if box:
                        m = 12
                        im = im.crop((max(0, box[0] - m), max(0, box[1] - m), min(im.width, box[2] + m), min(im.height, box[3] + m)))
                else:
                    pix = pg.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
                    im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                out = io.BytesIO()
                im.save(out, "PNG", dpi=(round(72 * zoom),) * 2, compress_level=3)
                pages.append({"png": "data:image/png;base64," + base64.b64encode(out.getvalue()).decode("ascii"),
                              "w": im.width, "h": im.height, "dpi": round(72 * zoom)})
        except Exception as e:   # pragma: no cover - odd PDFs
            logger.exception("[headcover-studio] pdf pages failed")
            return jsonify({"error": f"Couldn't read that PDF: {e}"}), 400
        return jsonify({"ok": True, "pages": pages, "count": doc.page_count})

    @app.route("/api/headcover-studio/custom-art/<file_id>", methods=["GET"])
    @login_required
    def headcover_studio_custom_art_get(file_id):
        """?preview=1: the small copy for the 3D proof; otherwise the full-size PNG (the production flat)."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{10,80}", file_id or ""):
            return jsonify({"error": "Bad file id."}), 400
        try:
            drive = get_drive()
            meta = drive.files().get(fileId=file_id, fields="id,name,appProperties", supportsAllDrives=True).execute()
            if (meta.get("appProperties") or {}).get("jrCustomArt") != "1":
                return jsonify({"error": "Not custom art."}), 404
            png = _download(drive, file_id)
        except Exception:   # pragma: no cover - Drive errors
            logger.exception("[headcover-studio] custom art get failed")
            return jsonify({"error": "That art couldn't be loaded from Drive."}), 502
        if request.args.get("preview"):
            png = art_preview(png)
        return app.response_class(png, mimetype="image/png", headers={"Cache-Control": "private, max-age=86400"})

    @app.route("/api/headcover-studio/crash-report", methods=["POST"])
    @login_required
    def headcover_studio_crash_report():
        """The Studio crashed or was killed last time (tablets): its breadcrumbs (last steps, design count, memory),
        kept in Drive so they can be looked at."""
        body = request.get_json(silent=True) or {}
        raw = json.dumps(body, indent=1)[:200000]
        try:
            drive = get_drive()
            stamp = datetime.datetime.utcnow().strftime("%Y-%m-%d %H-%M-%S")
            dev = re.sub(r"[^A-Za-z0-9 _-]+", "", str(body.get("device") or "device"))[:40]
            upload_bytes(io.BytesIO(raw.encode("utf-8")), f"{stamp} – {dev}.json", "application/json", _folder_id(drive, CRASH_FOLDER))
            return jsonify({"ok": True})
        except Exception as e:   # pragma: no cover - Drive errors
            logger.exception("[headcover-studio] crash report failed")
            return jsonify({"error": str(e)}), 500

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
            mf = request.files.get("manifest")   # a file part when big (many designs with recipes)
            manifest = json.loads((mf.read().decode("utf-8") if mf else request.form.get("manifest")) or "{}")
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
        drawn = [d for d in designs if isinstance(d.get("studio"), dict) and (d["studio"].get("spec") or {}).get("kind") != "custom"]
        if drawn and STUDIO_LOGO_FILE not in extra:   # custom art carries its own picture
            return jsonify({"error": "The logo didn't come through with the designs."}), 400
        manifest = {
            "schemaVersion": 1,
            "presentationId": str(manifest.get("presentationId") or ""),
            "designNumber": str(manifest.get("designNumber") or ""),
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
                body = {"description": "JR & Co. Headcover Studio presentation (upload this PDF on the order form)"}
                if manifest.get("designNumber"):   # so an approved order can find its PDF without anyone hunting for it
                    body["appProperties"] = {"jrPdfFor": manifest["designNumber"]}
                drive.files().update(fileId=res["id"], body=body, supportsAllDrives=True).execute()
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
            folder, candidates = _match(drive, club, _customer_folders(drive))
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
                if norm_name(folder["name"]) != norm_name(club):
                    _remember_folder(drive, club, folder_id)
            else:
                folder, candidates = _match(drive, club, folders)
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

    # ---- Needlepoint logo library: every logo from every saved Needlepoint Studio design, by customer ----
    try:
        import needlepoint_library
        needlepoint_library.register(app, login_required=login_required, get_drive=get_drive, folder_id=_folder_id,
                                     download=_download, logger=logger, needlepoint_folder=NEEDLEPOINT_FOLDER)
    except Exception:   # pragma: no cover
        logger.exception("[headcover-studio] needlepoint logo library failed to load")
