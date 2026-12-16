"""
Drive side of a sales rep's design request (rep_portal.RepDesk.files).

  stage(name, mime, data, rep)        a rep's upload, parked in Design/RepUploads until the request is sent
  club_folder(club)                   the club's folder in My Drive/Design (found the way the Studio finds it, or made)
  move(file_id, folder_id, name)      an upload into the club's folder, renamed ("Logo - crest.ai")
  read(file_id)                       (bytes, mime, name)
  studio_png(file_id)                 a picture the Studio can open: PNG/JPG/SVG/WebP as they are; PDF and Illustrator
                                      files drawn as a PNG; PSD as its saved image; EPS from its preview when it has one
  put_draft(draft_id, name, text, upd)  a Studio session in the Sessions list (Design/StudioDrafts), same as a device's
"""
from __future__ import annotations

import io
import logging
import struct

import headcover_studio as hs

log = logging.getLogger("portal")

STAGING_FOLDER = "RepUploads"


class RepFiles:
    def __init__(self, get_drive, list_children, create_folder, upload_bytes):
        self.get_drive = get_drive
        self.list_children = list_children
        self.create_folder = create_folder
        self.upload_bytes = upload_bytes
        hs.NOT_CUSTOMERS.add(hs.norm_name(STAGING_FOLDER))

    def _folder(self, drive, name):
        for f in self.list_children(drive, hs.CUSTOMER_PARENT_ID):
            if f.get("mimeType") == hs.FOLDER_MIME and hs.norm_name(f.get("name")) == hs.norm_name(name):
                return f["id"]
        return self.create_folder(drive, name, hs.CUSTOMER_PARENT_ID)

    def stage(self, name, mime, data, rep=""):
        drive = self.get_drive()
        fid = self._folder(drive, STAGING_FOLDER)
        got = self.upload_bytes(io.BytesIO(data), name, mime, fid, resumable=len(data) > 5 * 1024 * 1024)
        try:
            drive.files().update(fileId=got["id"], body={"appProperties": {"jrRepUpload": "1", "jrRep": (rep or "")[:80]}},
                                 supportsAllDrives=True).execute()
        except Exception:   # pragma: no cover - only a label
            log.exception("[reps] labelling upload %s", got.get("id"))
        return {"id": got["id"]}

    def club_folder(self, club):
        """{id, name, url}: the club's folder in Design, matched like the Studio does (CC = Country Club, CamelCase
        folder names, a folder picked for this club before). A close name with no exact match is used when it's the
        same club by the portal's rules, so a near-duplicate folder isn't made."""
        drive = self.get_drive()
        folders = [{"id": f["id"], "name": f["name"]} for f in self.list_children(drive, hs.CUSTOMER_PARENT_ID)
                   if f.get("mimeType") == hs.FOLDER_MIME]
        folder, candidates = hs.match_folder(club, folders)
        if not folder and candidates:
            from portal import names_match
            folder = next((c for c in candidates if names_match(c["name"], club)), None)
        created = False
        if not folder:
            folder = {"id": self.create_folder(drive, club, hs.CUSTOMER_PARENT_ID), "name": club}
            created = True
        return {"id": folder["id"], "name": folder["name"], "created": created,
                "url": f"https://drive.google.com/drive/folders/{folder['id']}"}

    def move(self, file_id, folder_id, name):
        drive = self.get_drive()
        meta = drive.files().get(fileId=file_id, fields="parents", supportsAllDrives=True).execute()
        drive.files().update(fileId=file_id, addParents=folder_id, removeParents=",".join(meta.get("parents") or []),
                             body={"name": name}, supportsAllDrives=True).execute()

    def read(self, file_id):
        drive = self.get_drive()
        meta = drive.files().get(fileId=file_id, fields="name,mimeType", supportsAllDrives=True).execute()
        from googleapiclient.http import MediaIoBaseDownload
        buf = io.BytesIO()
        dl = MediaIoBaseDownload(buf, drive.files().get_media(fileId=file_id, supportsAllDrives=True))
        done = False
        while not done:
            _, done = dl.next_chunk()
        return buf.getvalue(), meta.get("mimeType") or "application/octet-stream", meta.get("name") or "file"

    def studio_png(self, file_id):
        data, mime, name = self.read(file_id)
        return to_picture(data, name)

    def put_draft(self, draft_id, name, text, upd):
        from googleapiclient.http import MediaIoBaseUpload
        drive = self.get_drive()
        fid = self._folder(drive, hs.DRAFTS_FOLDER)
        props = {"jrDraftId": draft_id, "club": (name or "Untitled session")[:120], "upd": str(int(upd)), "count": "0",
                 "locked": "0", "designNo": ""}
        q = f"'{fid}' in parents and trashed = false and appProperties has {{ key='jrDraftId' and value='{draft_id}' }}"
        old = (drive.files().list(q=q, fields="files(id,appProperties)", pageSize=5, supportsAllDrives=True,
                                  includeItemsFromAllDrives=True).execute().get("files") or [])
        fname = f"{hs._safe_name(name)} – {draft_id}.json"
        body = text.encode("utf-8")
        if old:
            drive.files().update(fileId=old[0]["id"], body={"name": fname, "appProperties": props},
                                 media_body=MediaIoBaseUpload(io.BytesIO(body), mimetype="application/json"),
                                 supportsAllDrives=True).execute()
        else:
            got = self.upload_bytes(io.BytesIO(body), fname, "application/json", fid)
            drive.files().update(fileId=got["id"], body={"appProperties": props}, supportsAllDrives=True).execute()


def to_picture(data: bytes, name: str = ""):
    """Bytes of a file a browser can draw (PNG, JPG, GIF, WebP and SVG as they are; the rest made into a PNG), or None."""
    head = data[:16]
    if head.startswith(b"\x89PNG") or head[:3] == b"\xff\xd8\xff" or head[:4] == b"GIF8" or (head[:4] == b"RIFF" and data[8:12] == b"WEBP"):
        return data
    text_head = data[:400].lstrip().lower()
    if text_head.startswith(b"<?xml") or text_head.startswith(b"<svg") or b"<svg" in data[:2000].lower():
        return data
    import vector_logo
    try:
        if vector_logo.pdf_part(data) is not None:
            return vector_logo.logo_png(data)
    except ValueError:
        pass   # an Illustrator file saved without PDF compatibility: try its preview below
    from PIL import Image
    if head.startswith(b"8BPS"):
        try:
            im = Image.open(io.BytesIO(data))
            im.load()
            return _png(im)
        except Exception:
            return None
    eps = _eps_preview(data)
    if eps is not None:
        return eps
    try:   # TIFF, BMP and the like
        im = Image.open(io.BytesIO(data))
        im.load()
        return _png(im)
    except Exception:
        return None


def _png(im):
    if im.mode not in ("RGB", "RGBA"):
        im = im.convert("RGBA")
    if max(im.size) > 3000:
        k = 3000 / max(im.size)
        im = im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))))
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


def _eps_preview(data: bytes):
    """The TIFF preview a 'DOS EPS' file carries (most Illustrator and Photoshop EPS files do), as a PNG."""
    if data[:4] != b"\xc5\xd0\xd3\xc6" or len(data) < 30:
        return None
    try:
        _, _, _, _, _, tiff_at, tiff_len = struct.unpack("<IIIIIII", data[:28])
        if not tiff_at or not tiff_len:
            return None
        from PIL import Image
        im = Image.open(io.BytesIO(data[tiff_at:tiff_at + tiff_len]))
        im.load()
        return _png(im)
    except Exception:
        return None
