"""
Embroidery Drafts: order folders that hold Claude's ####_draft.EMB but no final from Justin yet.

Drive is only read when someone opens the Drafts tab or presses Refresh (plus one
light, cached name search for the scheduler's gold needle). No background polling.

A "final" is ####_final*.DST, or any .EMB in the folder whose name doesn't say "draft".
Only numbered folders directly under the Orders folder count (skips _Adhoc etc.).
"""
from __future__ import annotations

import re
import threading
import time
from typing import Any, Dict, Iterable, List, Optional

ORDERS_FOLDER_ID = "1n6RX0SumEipD5Nb3pUIgO5OtQFfyQXYz"
FOLDER_MIME = "application/vnd.google-apps.folder"

_NUM_RE = re.compile(r"^\d{1,6}$")
_DRAFT_EMB_RE = re.compile(r"^(\d{1,6})_draft\.emb$", re.IGNORECASE)

# Words that name the product, not the design (used to group sets like 1807 driver / 1808 fairway).
_PRODUCT_WORDS = {
    "driver", "drivers", "fairway", "fairways", "fw", "hybrid", "hybrids", "blade", "blades",
    "mallet", "mallets", "mid", "cs", "center", "centre", "shaft", "shafted", "putter",
    "putters", "cover", "covers", "headcover", "headcovers", "wood", "woods", "utility",
    "rescue", "dr", "hy", "df3", "front", "back", "full",
}
_IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp")
_MOCKUP_HINT = re.compile(r"mock|preview|proof|flat|render", re.IGNORECASE)


# ---------- pure helpers (tested) ----------

def is_draft_emb(name: str, order: str) -> bool:
    m = _DRAFT_EMB_RE.match(str(name or "").strip())
    return bool(m and m.group(1) == str(order))


def is_final_file(name: str) -> bool:
    n = str(name or "").strip().lower()
    if n.endswith(".dst") and "_final" in n:
        return True
    if n.endswith(".emb") and "draft" not in n:
        return True
    if n.endswith(".pdf") and "_stamped" in n:
        return True
    return False


def pick_mockup(files: Iterable[dict]) -> Optional[dict]:
    """Best mockup image in an order folder (skips Wilcom DGT bitmaps and Claude's drafts)."""
    imgs = []
    for f in files or []:
        name = str(f.get("name") or "")
        low = name.lower()
        if not low.endswith(_IMAGE_EXT) or "draft" in low:
            continue
        imgs.append(f)
    if not imgs:
        return None

    def score(f):
        name = str(f.get("name") or "")
        hinted = 1 if _MOCKUP_HINT.search(name) else 0
        try:
            size = int(f.get("size") or 0)
        except Exception:
            size = 0
        return (hinted, size)

    return max(imgs, key=score)


def design_key(company: str, design: str, product: str = "") -> str:
    """Company + design with product words removed, so a driver/fairway/hybrid set shares one key."""
    strip = set(_PRODUCT_WORDS)
    for w in re.findall(r"[a-z0-9]+", str(product or "").lower()):
        strip.add(w)
    words = [w for w in re.findall(r"[a-z0-9&]+", str(design or "").lower()) if w not in strip]
    comp = " ".join(re.findall(r"[a-z0-9&]+", str(company or "").lower()))
    if not words or not comp:
        return ""
    return comp + "|" + " ".join(words)


def parse_due(val) -> Optional[str]:
    """Production Orders 'Due Date' (sheet serial, ISO, M/D/YYYY, M/D/YY or M/D) -> 'YYYY-MM-DD'."""
    from datetime import date, timedelta

    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        if isinstance(val, (int, float)):
            return (date(1899, 12, 30) + timedelta(days=float(val))).isoformat()
        t = str(val).strip().split()[0].split("T")[0]
        if re.match(r"^\d{4}-\d{1,2}-\d{1,2}$", t):
            y, m, d = (int(x) for x in t.split("-"))
            return date(y, m, d).isoformat()
        if re.match(r"^\d{5}(\.\d+)?$", t):
            return (date(1899, 12, 30) + timedelta(days=float(t))).isoformat()
        parts = [p for p in re.split(r"[/.-]", t) if p]
        if len(parts) in (2, 3) and all(p.isdigit() for p in parts):
            m, d = int(parts[0]), int(parts[1])
            y = int(parts[2]) if len(parts) == 3 else date.today().year
            if y < 100:
                y += 2000
            return date(y, m, d).isoformat()
    except Exception:
        return None
    return None


def _is_done_stage(stage: str) -> bool:
    s = str(stage or "").strip().lower()
    return s in {"complete", "completed", "shipped", "cancelled", "canceled"}


def _past_digitizing(stage: str) -> bool:
    """Complete, shipped, cancelled, or already in sewing: the embroidery is done."""
    s = str(stage or "").strip().lower()
    return _is_done_stage(s) or s in {"sewing", "sew"}


def build_cards(
    folders: Dict[str, dict],
    folder_files: Dict[str, List[dict]],
    orders: Dict[str, dict],
    notes_by_order: Optional[Dict[str, List[dict]]] = None,
) -> List[dict]:
    """
    folders: order# -> {"id": folderId}
    folder_files: folderId -> list of {id, name, mimeType, size}
    orders: order# -> Production Orders row dict
    """
    cards = []
    drafted = set()
    for order, folder in folders.items():
        files = folder_files.get(folder["id"]) or []
        draft = next((f for f in files if is_draft_emb(f.get("name"), order)), None)
        if not draft:
            continue
        drafted.add(order)
        if any(is_final_file(f.get("name")) for f in files):
            continue
        row = orders.get(order)
        # Not in Production Orders (old/archived) or already past embroidery: nothing to approve.
        if orders and (row is None or _past_digitizing(row.get("Stage"))):
            continue
        row = row or {}
        mock = pick_mockup(files)
        cards.append(
            {
                "order": order,
                "folderId": folder["id"],
                "draftName": draft.get("name"),
                "draftModified": draft.get("modifiedTime"),
                "company": str(row.get("Company Name") or "").strip(),
                "design": str(row.get("Design") or "").strip(),
                "product": str(row.get("Product") or "").strip(),
                "dueDate": parse_due(row.get("Due Date")) or "",
                "mockupFileId": mock.get("id") if mock else None,
                "mockupName": mock.get("name") if mock else None,
                "previewRaw": str(row.get("Preview") or row.get("Image") or ""),
                "waiting": [],
                "notes": (notes_by_order or {}).get(order) or [],
            }
        )

    # Sets: open orders with the same company + design that have no draft yet wait on the lowest drafted order.
    by_key: Dict[str, List[dict]] = {}
    for c in cards:
        row = orders.get(c["order"]) or {}
        k = design_key(row.get("Company Name"), row.get("Design"), row.get("Product"))
        if k:
            by_key.setdefault(k, []).append(c)
    if by_key:
        for order, row in orders.items():
            if order in drafted or _past_digitizing(row.get("Stage")):
                continue
            prod = str(row.get("Product") or "").lower().replace(" ", "")
            if "needlepoint" in prod or "keyfob" in prod:
                continue  # needlepoint isn't digitized in Wilcom, so it never waits on a draft
            k = design_key(row.get("Company Name"), row.get("Design"), row.get("Product"))
            group = by_key.get(k)
            if not group:
                continue
            lead = min(group, key=lambda c: int(c["order"]))
            lead["waiting"].append(
                {
                    "order": order,
                    "product": str(row.get("Product") or "").strip(),
                    "dueDate": parse_due(row.get("Due Date")) or "",
                }
            )
        for c in cards:
            c["waiting"].sort(key=lambda w: int(w["order"]))

    # Cards that other orders are waiting on go first; within each group, soonest due date first
    # (no due date last), then order number.
    # A card holding up a set sorts by the soonest due date anywhere in that set.
    def _soonest(c):
        dates = [d for d in [c["dueDate"]] + [w.get("dueDate") for w in c["waiting"]] if d]
        return min(dates) if dates else "9999-99-99"

    cards.sort(key=lambda c: (0 if c["waiting"] else 1, _soonest(c), int(c["order"])))
    return cards


# ---------- review notes (Justin -> watcher) ----------
# ####_review_notes.json : written by the app, {"order", "notes": [{id, text, createdAt, by}]}
# ####_review_reply*.json: written by the watcher, {"order", "done": [{noteId, doneAt, summary}]}
# The watcher only ever adds its own reply files; it never edits the notes file.

NOTES_SUFFIX = "_review_notes.json"
REPLY_MARK = "_review_reply"
MAX_NOTE_CHARS = 2000


def notes_file_name(order: str) -> str:
    return f"{order}{NOTES_SUFFIX}"


def is_reply_file(name: str, order: str) -> bool:
    n = str(name or "").strip().lower()
    return n.startswith(f"{order}{REPLY_MARK}") and n.endswith(".json")


def merge_notes(notes_doc: Optional[dict], reply_docs: List[dict]) -> List[dict]:
    """Notes with status: 'pending' until a watcher reply names the note id, then 'done'."""
    done: Dict[str, dict] = {}
    for doc in reply_docs or []:
        for d in (doc or {}).get("done") or []:
            nid = str(d.get("noteId") or "")
            if nid:
                done[nid] = d
    out = []
    for n in (notes_doc or {}).get("notes") or []:
        nid = str(n.get("id") or "")
        r = done.get(nid)
        out.append(
            {
                "id": nid,
                "text": str(n.get("text") or ""),
                "createdAt": n.get("createdAt"),
                "status": "done" if r else "pending",
                "doneAt": (r or {}).get("doneAt"),
                "summary": (r or {}).get("summary") or "",
            }
        )
    return out


def add_note(notes_doc: Optional[dict], order: str, text: str, now_iso: str) -> dict:
    text = str(text or "").strip()[:MAX_NOTE_CHARS]
    if not text:
        raise ValueError("Note is empty")
    doc = dict(notes_doc or {})
    doc["order"] = str(order)
    notes = list(doc.get("notes") or [])
    nid = "n" + re.sub(r"[^0-9]", "", now_iso)[:14] + str(len(notes) + 1)
    notes.append({"id": nid, "text": text, "createdAt": now_iso, "by": "Justin"})
    doc["notes"] = notes
    return doc


# ---------- Drive reads ----------

def _list_all(svc, q: str, fields: str) -> List[dict]:
    out, token = [], None
    while True:
        resp = (
            svc.files()
            .list(
                q=q,
                fields=f"nextPageToken, files({fields})",
                pageSize=1000,
                pageToken=token,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            )
            .execute()
        )
        out.extend(resp.get("files") or [])
        token = resp.get("nextPageToken")
        if not token:
            return out


def list_order_folders(svc, orders_folder_id: str = ORDERS_FOLDER_ID) -> Dict[str, dict]:
    rows = _list_all(
        svc,
        f"'{orders_folder_id}' in parents and mimeType = '{FOLDER_MIME}' and trashed = false",
        "id, name",
    )
    out = {}
    for r in rows:
        name = str(r.get("name") or "").strip()
        if _NUM_RE.match(name) and name not in out:
            out[name] = {"id": r["id"]}
    return out


def search_draft_embs(svc) -> List[dict]:
    """One name search across Drive for Claude's drafts (the scheduler needle uses only this)."""
    rows = _list_all(
        svc,
        f"name contains '_draft' and mimeType != '{FOLDER_MIME}' and trashed = false",
        "id, name, parents",
    )
    out = []
    for r in rows:
        m = _DRAFT_EMB_RE.match(str(r.get("name") or "").strip())
        if m:
            out.append({"order": m.group(1), "id": r["id"], "parents": r.get("parents") or []})
    return out


_FINISHED_RE = re.compile(r"^(\d{1,6})_(final[^.]*\.dst|stamped[^.]*\.pdf)$", re.IGNORECASE)


def search_finished(svc) -> List[dict]:
    """Orders Justin has finished: ####_final*.DST or ####_Stamped*.pdf (two cheap name searches)."""
    out = []
    for word in ("_final", "_Stamped"):
        rows = _list_all(
            svc,
            f"name contains '{word}' and mimeType != '{FOLDER_MIME}' and trashed = false",
            "id, name, parents",
        )
        for r in rows:
            m = _FINISHED_RE.match(str(r.get("name") or "").strip())
            if m:
                out.append({"order": m.group(1), "parents": r.get("parents") or []})
    return out


def list_folder_files(svc, folder_ids: List[str], batch: int = 40) -> Dict[str, List[dict]]:
    out: Dict[str, List[dict]] = {fid: [] for fid in folder_ids}
    for i in range(0, len(folder_ids), batch):
        chunk = folder_ids[i : i + batch]
        q = "(" + " or ".join(f"'{fid}' in parents" for fid in chunk) + ") and trashed = false"
        for f in _list_all(svc, q, "id, name, mimeType, size, modifiedTime, parents"):
            for p in f.get("parents") or []:
                if p in out:
                    out[p].append(f)
    return out


def _read_json(svc, file_id: str) -> Optional[dict]:
    import json

    try:
        raw = svc.files().get_media(fileId=file_id, supportsAllDrives=True).execute()
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        data = json.loads(raw or "{}")
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def read_card_notes(svc, order: str, files: List[dict]) -> List[dict]:
    notes_f = next((f for f in files if str(f.get("name") or "").lower() == notes_file_name(order).lower()), None)
    if not notes_f:
        return []
    replies = [_read_json(svc, f["id"]) for f in files if is_reply_file(f.get("name"), order)]
    return merge_notes(_read_json(svc, notes_f["id"]), [r for r in replies if r])


def find_order_folder(svc, order: str, orders_folder_id: str = ORDERS_FOLDER_ID) -> Optional[str]:
    if not _NUM_RE.match(str(order)):
        return None
    rows = _list_all(
        svc,
        f"'{orders_folder_id}' in parents and name = '{order}' and mimeType = '{FOLDER_MIME}' and trashed = false",
        "id, name",
    )
    return rows[0]["id"] if rows else None


def save_note(svc, order: str, text: str, now_iso: str) -> List[dict]:
    """Append a note to ####_review_notes.json in the order folder (created if missing)."""
    import json
    from googleapiclient.http import MediaIoBaseUpload
    import io

    folder_id = find_order_folder(svc, order)
    if not folder_id:
        raise LookupError(f"No Orders folder for {order}")
    files = _list_all(svc, f"'{folder_id}' in parents and trashed = false", "id, name, mimeType")
    notes_f = next((f for f in files if str(f.get("name") or "").lower() == notes_file_name(order).lower()), None)
    doc = add_note(_read_json(svc, notes_f["id"]) if notes_f else None, order, text, now_iso)
    body = io.BytesIO(json.dumps(doc, indent=2).encode("utf-8"))
    media = MediaIoBaseUpload(body, mimetype="application/json", resumable=False)
    if notes_f:
        svc.files().update(fileId=notes_f["id"], media_body=media, supportsAllDrives=True).execute()
    else:
        svc.files().create(
            body={"name": notes_file_name(order), "parents": [folder_id], "mimeType": "application/json"},
            media_body=media,
            fields="id",
            supportsAllDrives=True,
        ).execute()
    replies = [_read_json(svc, f["id"]) for f in files if is_reply_file(f.get("name"), order)]
    return merge_notes(doc, [r for r in replies if r])


# ---------- cached "attempted" set for the scheduler needle ----------

_LOCK = threading.Lock()
_ATTEMPTED: Dict[str, Any] = {"orders": [], "ts": 0.0}
ATTEMPTED_TTL = 30 * 60


def set_attempted(orders: Iterable[str]) -> None:
    with _LOCK:
        _ATTEMPTED["orders"] = sorted({str(o) for o in orders}, key=int)
        _ATTEMPTED["ts"] = time.time()


def get_attempted(svc_factory, force: bool = False) -> List[str]:
    with _LOCK:
        fresh = (time.time() - _ATTEMPTED["ts"]) < ATTEMPTED_TTL
        if fresh and not force:
            return list(_ATTEMPTED["orders"])
    folders = list_order_folders(svc_factory())
    folder_ids = {v["id"]: k for k, v in folders.items()}
    in_folder = lambda d: any(folder_ids.get(p) == d["order"] for p in d["parents"])
    finished = {d["order"] for d in search_finished(svc_factory()) if in_folder(d)}
    found = [d["order"] for d in search_draft_embs(svc_factory()) if in_folder(d) and d["order"] not in finished]
    set_attempted(found)
    return list(_ATTEMPTED["orders"])


def collect(svc, orders: Dict[str, dict]) -> dict:
    """Full Drafts-tab check: a few Drive list calls total."""
    folders = list_order_folders(svc)
    by_folder_id = {v["id"]: k for k, v in folders.items()}
    drafts = search_draft_embs(svc)
    candidates: Dict[str, dict] = {}
    for d in drafts:
        for p in d["parents"]:
            if by_folder_id.get(p) == d["order"]:
                candidates[d["order"]] = folders[d["order"]]
    files = list_folder_files(svc, [c["id"] for c in candidates.values()])
    set_attempted(
        o for o, f in candidates.items()
        if not any(is_final_file(x.get("name")) for x in files.get(f["id"]) or [])
    )
    notes_by_order = {}
    for order, folder in candidates.items():
        fl = files.get(folder["id"]) or []
        if any(str(f.get("name") or "").lower() == notes_file_name(order).lower() for f in fl):
            notes_by_order[order] = read_card_notes(svc, order, fl)
    cards = build_cards(candidates, files, orders, notes_by_order)
    return {"cards": cards, "attempted": list(_ATTEMPTED["orders"])}
