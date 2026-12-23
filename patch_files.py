"""Circle Patch laser files.

The order form draws a circle patch order's DXFs (two cut circles and the engraving sheet) and its two LightBurn files
(LASER-<order>-JIG and LASER-<order>-ENGRAVE, opened by JR Scan on the laser computer) in the browser, from the
Headcover Studio's own drawing, once the order has its number. This saves them in that order's Drive folder.
Sending them again (an edited order) replaces the files instead of adding copies.
"""
from __future__ import annotations

import re
from io import BytesIO

MAX_FILES = 6
MAX_BYTES = 15 * 1024 * 1024
_NAME = re.compile(r"^[\w .+()-]{1,140}\.dxf$", re.I)


def check_files(order, files):
    """-> (list of (name, bytes), error). Only DXFs and LightBurn files named for this order get through."""
    order = str(order or "").strip()
    if not re.fullmatch(r"[0-9]{1,6}", order):
        return [], "That order number isn't valid."
    if not files or len(files) > MAX_FILES:
        return [], "No laser files were sent."
    out = []
    for name, raw in files:
        name = str(name or "").strip()
        if re.fullmatch(rf"LASER-{order}-(JIG|ENGRAVE)\.lbrn2", name):
            if not raw or len(raw) > MAX_BYTES or b"<LightBurnProject" not in raw[:400]:
                return [], f"{name} isn't a readable LightBurn file."
            out.append((name, raw))
            continue
        if not _NAME.match(name) or not name.startswith(f"{order}_"):
            return [], f"{name or 'A file'} isn't a laser file for order {order}."
        if not raw or len(raw) > MAX_BYTES or b"SECTION" not in raw[:400]:
            return [], f"{name} isn't a readable DXF."
        out.append((name, raw))
    return out, None


def save_files(drive, folder_id, files):
    """Put the files in the folder; one already there with the same name is replaced."""
    from googleapiclient.http import MediaIoBaseUpload

    saved = []
    for name, raw in files:
        found = (
            drive.files()
            .list(q=f"name = '{name}' and trashed = false and '{folder_id}' in parents", fields="files(id)",
                  pageSize=5, supportsAllDrives=True, includeItemsFromAllDrives=True)
            .execute().get("files", [])
        )
        mime = "application/xml" if name.endswith(".lbrn2") else "application/dxf"
        media = MediaIoBaseUpload(BytesIO(raw), mimetype=mime, resumable=False)
        if found:
            drive.files().update(fileId=found[0]["id"], media_body=media, fields="id", supportsAllDrives=True).execute()
        else:
            drive.files().create(body={"name": name, "parents": [folder_id], "mimeType": mime},
                                 media_body=media, fields="id", supportsAllDrives=True).execute()
        saved.append(name)
    return saved


def register_routes(app, *, login_required, get_drive, logger, find_folder=None):
    from flask import jsonify, request

    if find_folder is None:
        from embroidery_drafts import find_order_folder as find_folder

    @app.route("/api/headcover-studio/order-laser-files/<order>", methods=["POST", "OPTIONS"], endpoint="order_laser_files_api")
    @login_required
    def order_laser_files(order):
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
            logger.exception("[patch-files] order %s", order)
            return jsonify({"error": "The laser files couldn't be saved to Drive."}), 502
