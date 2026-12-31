"""
Read-only bridge from the Client Portal to Headcover Studio sessions in Drive.

The Studio saves each design project as a JSON file in Design/StudioSessions (appProperties:
jrDesignNo, club, count, jrSessionKey) with a small thumbnail (jrThumbFor), and the customer's
copy of the proofs as a PDF in Design/CustomerShares (appProperties: jrShare = the session key).

A session counts as "sent to the customer" once its customer copy exists, so drafts never show
up in a club's portal. Nothing here writes to Drive.
"""
from __future__ import annotations

import io
import re
import threading
import datetime as _dt
import time

import headcover_studio as hs

CACHE_SECONDS = 300   # Drive listings; new proofs show up within five minutes


def batch_settled(batch, minutes=45):
    """A save's picture batch (its Date.now() in ms) is done uploading once it's this old."""
    try:
        return time.time() - int(batch) / 1000 > minutes * 60
    except (TypeError, ValueError):
        return True


class StudioLink:
    def __init__(self, get_drive, list_children, logger=None):
        self.get_drive = get_drive
        self.list_children = list_children
        self.log = logger
        self._cache = (0.0, None)
        self._order3d = {}
        self._lock = threading.Lock()

    def _folder(self, drive, name):
        for f in self.list_children(drive, hs.CUSTOMER_PARENT_ID):
            if f.get("mimeType") == hs.FOLDER_MIME and hs.norm_name(f.get("name")) == hs.norm_name(name):
                return f["id"]
        return None

    def _files(self, drive, folder_id, fields="files(id,name,modifiedTime,appProperties)", delta=False):
        """Every file in the folder. delta: just after a Studio save, only ask Drive for what changed since the last
        full read and merge it in (a full read of the pictures folder takes ~8 s; the change is a second)."""
        raw = getattr(self, "_raw", None)
        if raw is None:
            raw = self._raw = {}
        got = raw.get((folder_id, fields))
        q = f"'{folder_id}' in parents and trashed = false"
        if delta and got and time.time() - got[0] < 1800:
            since = _dt.datetime.utcfromtimestamp(got[0] - 120).strftime("%Y-%m-%dT%H:%M:%S")   # two minutes' overlap
            q += f" and modifiedTime > '{since}'"
        out, token = [], None
        while True:
            res = drive.files().list(q=q, pageToken=token, pageSize=1000,
                                     fields=f"nextPageToken, {fields}", supportsAllDrives=True,
                                     includeItemsFromAllDrives=True).execute()
            out += res.get("files") or []
            token = res.get("nextPageToken")
            if not token:
                break
        if delta and got and "modifiedTime >" in q:
            merged = dict(got[1])
            for f in out:
                merged[f["id"]] = f
            raw[(folder_id, fields)] = (got[0], merged)   # the full read's time stays: the next delta covers it all
            return list(merged.values())
        raw[(folder_id, fields)] = (time.time(), {f["id"]: f for f in out})
        return out

    def sessions(self) -> list:
        """Every saved session that has a customer copy: [{number, club, updated, count, sessionId, thumbId, proofId}].
        Once read, the last copy is served while a fresh one loads in the background."""
        at, rows = self._cache
        if rows is not None and hs.SAVED_AT[0] > at and time.time() - at > 3:
            return self._load(force=True)   # something was saved since this listing: read it fresh, now
        if rows is not None:
            if time.time() - at >= CACHE_SECONDS and not getattr(self, "_refreshing", False):
                self._refreshing = True

                def refresh():
                    try:
                        self._load()
                    except Exception:
                        if self.log:
                            self.log.exception("[portal] studio refresh failed")
                    finally:
                        self._refreshing = False
                threading.Thread(target=refresh, daemon=True).start()
            return rows
        return self._load()

    def _load(self, force=False) -> list:
        with self._lock:
            at, rows = self._cache
            if rows is not None and time.time() - at < CACHE_SECONDS and not (force and hs.SAVED_AT[0] > at):
                return rows
            t0 = time.time()   # anything saved while this reads counts as newer than this listing
            drive = self.get_drive()
            sess_id, share_id = self._folder(drive, hs.SESSIONS_FOLDER), self._folder(drive, hs.SHARES_FOLDER)
            files = self._files(drive, sess_id, delta=force) if sess_id else []
            shares = {}
            for f in self._files(drive, share_id, delta=force) if share_id else []:
                tok = (f.get("appProperties") or {}).get("jrShare")
                if tok:
                    shares[tok] = f
            pics = {}   # session key -> pictures from its newest save only
            pic_id = self._folder(drive, getattr(hs, "PICTURES_FOLDER", "StudioPictures"))
            order3d = {}
            for f in self._files(drive, pic_id, delta=force) if pic_id else []:
                ap = f.get("appProperties") or {}
                if ap.get("jrOrder3d"):
                    order3d[ap["jrOrder3d"]] = f["id"]
                    continue
                k = ap.get("jrPicFor")
                if not k:
                    continue
                pics.setdefault(k, []).append({"id": f["id"], "batch": ap.get("jrBatch", ""), "letter": ap.get("jrLetter", ""),
                                               "product": ap.get("jrProduct", ""), "name": ap.get("jrName", ""),
                                               "base": ap.get("jrBase") == "1", "custom": {"1": True, "0": False}.get(ap.get("jrCustom") or ""), "designs": int(ap.get("jrDesigns") or 0),
                                               "all": [x for x in (ap.get("jrAll") or "").split(",") if x],
                                               "ver": ap.get("jrVer", ""),
                                               "only": [x for x in (ap.get("jrOnly") or "").split(",") if x],
                                               "mt": re.sub(r"[^0-9]", "", f.get("modifiedTime") or "")[:14]})
            self._order3d = order3d
            pic_ver = {}
            for k, lst in pics.items():
                newest = max(p["batch"] for p in lst)
                mine = [p for p in lst if p["batch"] == newest]
                got, want = {p["letter"] for p in mine}, max((p["designs"] for p in mine), default=0)
                # the designs in the newest save, once all of them are up; while its pictures are still going up (or
                # an upload stopped part way) the earlier designs stay too, so nothing drops out of the portal
                done = bool(want) and len(got) >= want   # older saves (no count): keep every design
                letters = got if done else {p["letter"] for p in lst}
                listed = next((p["all"] for p in mine if p.get("all")), None)
                if listed:   # the Studio says which designs the save has: those, unchanged ones keep their pictures
                    letters, done = set(listed) & {p["letter"] for p in lst}, True
                # each design on each product: its newest picture (a save that skipped a product keeps the last one)
                best = {}
                nv = mine[0]["ver"] if mine else ""
                # the products each design's newest save was limited to (the club's picks): a save skips the ones that
                # haven't changed, so their pictures are older but still current
                kept = {}
                for p in lst:
                    if p["letter"] not in kept or p["batch"] > kept[p["letter"]][0]:
                        kept[p["letter"]] = (p["batch"], p.get("only") or [])
                for p in lst:
                    # a picture left over from an older save that was drawn by an older Studio (a product since dropped
                    # from the design, e.g. Camo Text on the range finder): gone, never shown as the current design
                    if done and nv and p["batch"] != newest and p["ver"] != nv and (not listed or p["letter"] in got) \
                            and p["product"] not in kept[p["letter"]][1]:
                        continue
                    if p["letter"] in letters:
                        key = (p["letter"], p["product"])
                        if key not in best or p["batch"] > best[key]["batch"]:
                            best[key] = p
                # a design the club answered on: only the products they picked (the newest save of that design says which)
                only = {}
                for p in lst:
                    if p["letter"] in letters and (p["letter"] not in only or p["batch"] > only[p["letter"]][0]):
                        only[p["letter"]] = (p["batch"], p.get("only") or [])
                pics[k] = [p for p in best.values() if not only.get(p["letter"], ("", []))[1] or p["product"] in only[p["letter"]][1]]
                pic_ver[k] = mine[0]["ver"] if mine else ""   # the Studio version the newest save was drawn with
            thumbs = {}
            for f in files:
                t = (f.get("appProperties") or {}).get("jrThumbFor")
                if t:
                    thumbs[t] = f["id"]
            rows = []
            for f in files:
                ap = f.get("appProperties") or {}
                number = ap.get("jrDesignNo")
                if not number or ap.get("count") in (None, "", "0"):
                    continue
                share = shares.get(ap.get("jrSessionKey") or "")
                if not share:
                    continue   # never sent to the customer: a draft
                rows.append({"number": number, "club": ap.get("club", ""), "count": int(ap.get("count") or 0),
                             "updated": max(f.get("modifiedTime") or "", share.get("modifiedTime") or ""),
                             "sessionId": f["id"], "thumbId": thumbs.get(number), "proofId": share["id"],
                             "share": ap.get("jrSessionKey") or "",   # the QR code's token
                             "rep": ap.get("jrRep") or "", "request": ap.get("jrRequest") or "",
                             "pictures": pics.get(ap.get("jrSessionKey") or "", []),
                             "picVer": pic_ver.get(ap.get("jrSessionKey") or "", ""),
                             "orders": {k[4:]: v for k, v in ap.items() if k.startswith("ord_")}})
            rows.sort(key=lambda r: r["updated"], reverse=True)
            # every picture the portal shows now: Drive id -> its modified time (a picture link checks itself against
            # this instead of looking up the club and its designs)
            self._pic_mt = {p["id"]: p.get("mt", "") for r in rows for p in r["pictures"]}
            self._cache = (t0, rows)
            return rows

    def picture_current(self, fid, mt) -> bool:
        """Is this picture (at this modified time) one the portal shows right now? Old links answer no, so a page
        left open from before a re-save can never show the replaced design."""
        cur = getattr(self, "_pic_mt", {}).get(fid)
        if cur is None or (mt and cur and cur != mt):   # not in the last listing: maybe just uploaded, read again
            self.sessions()
            cur = getattr(self, "_pic_mt", {}).get(fid)
        return cur is not None and (not mt or not cur or cur == mt)

    def order_3d(self) -> dict:
        """order number -> Drive id of its 3D picture (made in the Studio from the order's flat)."""
        self.sessions()
        return dict(self._order3d)

    def download(self, file_id) -> bytes:
        from googleapiclient.http import MediaIoBaseDownload
        drive = self.get_drive()
        buf = io.BytesIO()
        dl = MediaIoBaseDownload(buf, drive.files().get_media(fileId=file_id, supportsAllDrives=True))
        done = False
        while not done:
            _, done = dl.next_chunk()
        return buf.getvalue()

    def image(self, file_id, small_bytes=600_000):
        """(bytes, mime) for a Drive picture used on an order, or None.
        Uses Drive's own 800px thumbnail (tens of KB) so a page of orders stays light on a phone;
        falls back to the file itself only when it's a small image."""
        drive = self.get_drive()
        try:
            meta = drive.files().get(fileId=file_id, fields="mimeType,size,thumbnailLink",
                                     supportsAllDrives=True).execute()
        except Exception:
            if self.log:
                self.log.warning("[portal] order image %s not readable", file_id)
            return None
        link = meta.get("thumbnailLink")
        if link:
            try:
                sized = re.sub(r"=s\d+$", "=s800", link) if re.search(r"=s\d+$", link) else link + "=s800"
                resp, content = drive._http.request(sized)
                if int(resp.status) == 200 and content:
                    return content, resp.get("content-type", "image/jpeg")
            except Exception:
                if self.log:
                    self.log.warning("[portal] thumbnail for %s failed", file_id)
        mime = meta.get("mimeType") or ""
        if mime.startswith("image/") and 0 < int(meta.get("size") or 0) <= small_bytes:
            return self.download(file_id), mime
        return None

    def forget(self):
        with self._lock:
            self._cache = (0.0, None)
