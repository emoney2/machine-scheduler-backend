"""Needlepoint logo library: every logo from every saved Needlepoint Studio design in Drive, grouped by customer.

The Needlepoint Studio's own library lives in one browser's storage, so on the web it only ever held the logos made on
that device. This reads the designs themselves instead: every .jrneedlepoint.json in Drive (the Studio's saves, and the
desktop app's files in the customer folders). Each logo layer is kept as its stitch cells and thread colors, the same
shape the Studio pastes, so the picker draws little pictures without any images.

Reading a design means downloading it (they're a few MB with their proofs inside), so what's been read is kept in a
small index file in Drive and only new or changed designs are read again; a call reads at most a handful and says how
many are still waiting, so the picker fills in as it goes."""

from __future__ import annotations

import hashlib
import io
import json
import time

from flask import jsonify, request

INDEX_NAME = "needlepoint-logo-library.json"
PER_CALL = 6            # designs read per call (each can be a few MB)
CALL_SECONDS = 35


def _logos_from_package(pkg: dict):
    doc = pkg.get("document") or {}
    palette = doc.get("palette") or []
    out = []
    for layer in pkg.get("layers") or []:
        logo = layer.get("logo") if layer.get("kind") == "logo" else None
        cells = (logo or {}).get("sourceCells")
        if not cells or not isinstance(cells, list) or not cells[0]:
            continue
        used = sorted({v for row in cells for v in row if isinstance(v, int) and v >= 0})
        if not used:
            continue
        remap = {v: i for i, v in enumerate(used)}
        colors = []
        for v in used:
            p = palette[v] if v < len(palette) and isinstance(palette[v], dict) else {}
            colors.append({"code": p.get("code") or "", "name": p.get("name") or "", "hex": p.get("hex") or "#ff00ff",
                           "resolved": bool(p.get("resolved"))})
        small = [[remap.get(v, -1) if isinstance(v, int) and v >= 0 else -1 for v in row] for row in cells]
        # trim empty edges
        ys = [y for y, row in enumerate(small) if any(v >= 0 for v in row)]
        xs = [x for x in range(len(small[0])) if any(row[x] >= 0 for row in small if x < len(row))]
        if not ys or not xs:
            continue
        small = [row[xs[0]:xs[-1] + 1] for row in small[ys[0]:ys[-1] + 1]]
        key = hashlib.sha1(json.dumps([small, [c["hex"].lower() for c in colors]]).encode()).hexdigest()[:16]
        out.append({"key": key, "name": layer.get("name") or logo.get("name") or "Logo", "cells": small, "colors": colors})
    # hand-drawn logos (Drawing layers, like the Cherokee head): put the drawings together and split them into
    # separate pictures wherever there's a gap of empty columns; belt-long stripes and borders are skipped
    draws = [l.get("cells") for l in pkg.get("layers") or [] if l.get("kind") == "drawing" and l.get("visible", True)
             and isinstance(l.get("cells"), list) and l.get("cells")]
    if draws:
        h = max(len(c) for c in draws); w = max(len(r) for c in draws for r in c)
        comp = [[-1] * w for _ in range(h)]
        for c in draws:
            for y, row in enumerate(c):
                for x, v in enumerate(row):
                    if isinstance(v, int) and v >= 0:
                        comp[y][x] = v
        filled = [any(comp[y][x] >= 0 for y in range(h)) for x in range(w)]
        x = 0
        while x < w:
            if not filled[x]:
                x += 1
                continue
            x0 = x
            while x < w and (filled[x] or (x + 1 < w and filled[x + 1])):   # a 1-column gap stays inside a logo
                x += 1
            x1 = x
            if 4 <= x1 - x0 <= 90:
                piece = [row[x0:x1] for row in comp]
                ys = [y for y, row in enumerate(piece) if any(v >= 0 for v in row)]
                piece = piece[ys[0]:ys[-1] + 1]
                if len(piece) >= 4:
                    used = sorted({v for row in piece for v in row if v >= 0})
                    remap = {v: i for i, v in enumerate(used)}
                    colors = []
                    for v in used:
                        p = palette[v] if v < len(palette) and isinstance(palette[v], dict) else {}
                        colors.append({"code": p.get("code") or "", "name": p.get("name") or "",
                                       "hex": p.get("hex") or "#ff00ff", "resolved": bool(p.get("resolved"))})
                    small = [[remap[v] if v >= 0 else -1 for v in row] for row in piece]
                    key = hashlib.sha1(json.dumps([small, [c["hex"].lower() for c in colors]]).encode()).hexdigest()[:16]
                    if all(o["key"] != key for o in out):
                        out.append({"key": key, "name": "Drawn logo", "cells": small, "colors": colors})
    return out, (doc.get("customerName") or "").strip(), (doc.get("name") or "").strip()


def register(app, *, login_required, get_drive, folder_id, download, logger, needlepoint_folder):
    cache = {"index": None, "file_id": None, "at": 0.0}

    def _load_index(drive):
        if cache["index"] is not None:
            return cache["index"]
        fid = folder_id(drive, needlepoint_folder)
        q = f"name = '{INDEX_NAME}' and '{fid}' in parents and trashed = false"
        files = drive.files().list(q=q, fields="files(id)", pageSize=1, supportsAllDrives=True,
                                   includeItemsFromAllDrives=True).execute().get("files") or []
        idx = {"files": {}}
        if files:
            cache["file_id"] = files[0]["id"]
            try:
                idx = json.loads(download(drive, files[0]["id"]).decode("utf-8"))
            except Exception:
                logger.exception("[np-library] index unreadable, starting over")
        cache["index"] = idx
        return idx

    def _save_index(drive, idx):
        from googleapiclient.http import MediaIoBaseUpload
        body = io.BytesIO(json.dumps(idx, separators=(",", ":")).encode("utf-8"))
        media = MediaIoBaseUpload(body, mimetype="application/json", resumable=False)
        if cache["file_id"]:
            drive.files().update(fileId=cache["file_id"], media_body=media, supportsAllDrives=True).execute()
        else:
            fid = folder_id(drive, needlepoint_folder)
            res = drive.files().create(body={"name": INDEX_NAME, "parents": [fid], "mimeType": "application/json"},
                                       media_body=media, fields="id", supportsAllDrives=True).execute()
            cache["file_id"] = res["id"]

    def _all_designs(drive):
        q = ("trashed = false and (name contains '.jrneedlepoint.json' or "
             "appProperties has { key='jrNeedlepoint' and value='1' } or "
             "(mimeType = 'application/json' and fullText contains 'jr-needlepoint-studio-package'))")
        out, token = [], None
        while True:
            res = drive.files().list(q=q, fields="nextPageToken, files(id,name,modifiedTime,parents)", pageSize=200,
                                     pageToken=token, supportsAllDrives=True, includeItemsFromAllDrives=True).execute()
            out += [f for f in res.get("files") or [] if f.get("name") != INDEX_NAME]
            token = res.get("nextPageToken")
            if not token:
                return out

    folder_names = {}

    def _customer_from_folders(drive, parents):
        """Design/<club>/Needlepoint/x.json -> <club> (skips Needlepoint-ish and Studio folders)."""
        pid, hops = (parents or [None])[0], 0
        while pid and hops < 3:
            if pid not in folder_names:
                try:
                    m = drive.files().get(fileId=pid, fields="id,name,parents", supportsAllDrives=True).execute()
                    folder_names[pid] = (m.get("name") or "", (m.get("parents") or [None])[0])
                except Exception:
                    folder_names[pid] = ("", None)
            name, parent = folder_names[pid]
            if name and not any(w in name.lower() for w in ("needlepoint", "studio", "design")):
                return name
            pid, hops = parent, hops + 1
        return ""

    @app.route("/api/needlepoint/logo-library", methods=["GET"])
    @login_required
    def needlepoint_logo_library():
        t0 = time.time()
        try:
            drive = get_drive()
            idx = _load_index(drive)
            files = _all_designs(drive)
            known = idx.setdefault("files", {})
            live = {f["id"] for f in files}
            for gone in [k for k in known if k not in live]:
                known.pop(gone, None)
            todo = [f for f in files if (known.get(f["id"]) or {}).get("modified") != f.get("modifiedTime")]
            done = 0
            for f in todo:
                if done >= PER_CALL or time.time() - t0 > CALL_SECONDS:
                    break
                try:
                    pkg = json.loads(download(drive, f["id"]).decode("utf-8"))
                    if pkg.get("kind") != "jr-needlepoint-studio-package":
                        raise ValueError("not a package")
                    logos, customer, design = _logos_from_package(pkg)
                except Exception:
                    logos, customer, design = [], "", ""
                customer = customer or _customer_from_folders(drive, f.get("parents")) or "No customer"
                known[f["id"]] = {"modified": f.get("modifiedTime"), "customer": customer,
                                  "design": design or f.get("name", ""), "logos": logos}
                done += 1
            if done:
                _save_index(drive, idx)
        except Exception:
            logger.exception("[np-library] failed")
            return jsonify({"error": "The logo library couldn't be read from Drive."}), 502
        # group by customer, one copy of each logo
        groups = {}
        for fid, rec in known.items():
            g = groups.setdefault(rec.get("customer") or "No customer", {})
            for lg in rec.get("logos") or []:
                if lg["key"] not in g:
                    g[lg["key"]] = {**lg, "design": rec.get("design", "")}
        customers = [{"customer": c, "logos": list(v.values())} for c, v in groups.items() if v]
        customers.sort(key=lambda x: x["customer"].lower())
        pending = sum(1 for f in files if (known.get(f["id"]) or {}).get("modified") != f.get("modifiedTime"))
        return jsonify({"customers": customers, "pending": pending, "designs": len(files)})
