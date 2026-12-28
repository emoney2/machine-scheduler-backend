"""Original Illustrator / EPS files for an order.

The order form turns a layout into a 300 dpi flat on JR & Co.'s cut pattern, right in the browser, and that flat is the
order's production file. The file it was made from is saved next to it in the order's Drive folder, once the order has its
number. Sending it again (an edited order) replaces it instead of adding a copy.
"""
from __future__ import annotations

import re
from io import BytesIO

MAX_FILES = 6
MAX_BYTES = 250 * 1024 * 1024
_EXT = re.compile(r"\.(ai|epsf?)$", re.I)


def check_files(order, files):
    """files: [(name, bytes)] -> ([(saved name, bytes)], error)."""
    order = str(order or "").strip()
    if not re.fullmatch(r"[0-9]{1,6}", order):
        return [], "That order number isn't valid."
    if not files or len(files) > MAX_FILES:
        return [], "No original art was sent."
    out, taken = [], set()
    for name, raw in files:
        name = re.sub(r"[^\w .&+(),-]+", " ", str(name or "")).strip()[-120:]
        if not _EXT.search(name):
            return [], f"{name or 'A file'} isn't an Illustrator or EPS file."
        head = (raw or b"")[:4096]
        if not (b"%PDF-" in head or head.startswith(b"%!PS") or head.startswith(b"\xc5\xd0\xd3\xc6")) or len(raw) > MAX_BYTES:
            return [], f"{name} isn't a readable Illustrator or EPS file."
        saved, n = f"{order}_original_{name}", 2
        while saved.lower() in taken:
            saved, n = f"{order}_original_{n}_{name}", n + 1
        taken.add(saved.lower())
        out.append((saved, raw))
    return out, None


def save_files(drive, folder_id, files):
    from googleapiclient.http import MediaIoBaseUpload

    for name, raw in files:
        found = (
            drive.files()
            .list(q=f"name = '{name}' and trashed = false and '{folder_id}' in parents", fields="files(id)",
                  pageSize=5, supportsAllDrives=True, includeItemsFromAllDrives=True)
            .execute().get("files", [])
        )
        mime = "application/illustrator" if name.lower().endswith(".ai") else "application/postscript"
        media = MediaIoBaseUpload(BytesIO(raw), mimetype=mime, resumable=len(raw) > 5 * 1024 * 1024)
        if found:
            drive.files().update(fileId=found[0]["id"], media_body=media, fields="id", supportsAllDrives=True).execute()
        else:
            drive.files().create(body={"name": name, "parents": [folder_id], "mimeType": mime},
                                 media_body=media, fields="id", supportsAllDrives=True).execute()
    return [n for n, _ in files]


def register_routes(app, *, login_required, get_drive, logger, find_folder=None):
    from flask import jsonify, request

    if find_folder is None:
        from embroidery_drafts import find_order_folder as find_folder

    @app.route("/api/orders/<order>/original-art", methods=["POST", "OPTIONS"], endpoint="order_original_art_api")
    @login_required
    def order_original_art(order):
        files, err = check_files(order, [(f.filename, f.read()) for f in request.files.getlist("files")])
        if err:
            return jsonify({"error": err}), 400
        try:
            drive = get_drive()
            folder = find_folder(drive, order)
            if not folder:
                return jsonify({"error": f"Order {order}'s folder wasn't found."}), 404
            return jsonify({"ok": True, "saved": save_files(drive, folder, files)})
        except Exception:
            logger.exception("[order-art] order %s", order)
            return jsonify({"error": "It couldn't be saved to Drive."}), 502
