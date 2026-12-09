"""Auto-digitizing queue: new orders wake Claude on the office Wilcom computer.

Flow
----
1. An order is submitted -> ``enqueue`` adds a job.
2. Orders that share a customer + design name form one *set* (driver, fairway,
   hybrid, blade, mallet ...). A new set waits a few minutes for the rest of
   its orders to be entered, then picks a *lead*: the biggest piece (driver
   first). Only the lead is digitized.
3. The lead's draft lands in ``awaiting_ok``. Justin approves it (after fixing
   the file if needed) -> every other piece in the set is released, built from
   the approved file. "Redo" sends the lead back to Claude with his note.
4. A set whose lead was approved within ``GROUP_WINDOW_DAYS`` reuses that
   approval for late additions to the set.

The office computer runs ``office_digitizing_agent.py``: it polls
``lease_next``, starts a fresh Claude session for the job, and reports back
with ``finish``.

Storage: in memory (Render runs one worker), cached to
``data/digitizing_jobs.json`` and mirrored to the Google Sheet tab
"Digitizing Queue" so it survives redeploys.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parent / "data"
STATE_PATH = DATA_DIR / "digitizing_jobs.json"
SHEET_TAB = os.environ.get("DIGITIZING_QUEUE_TAB", "Digitizing Queue")

SETTLE_SECONDS = float(os.environ.get("DIGITIZING_SET_SETTLE_SECONDS", "180"))
LEASE_SECONDS = float(os.environ.get("DIGITIZING_LEASE_SECONDS", str(90 * 60)))
HEARTBEAT_TIMEOUT = float(os.environ.get("DIGITIZING_AGENT_OFFLINE_SECONDS", "600"))
GROUP_WINDOW_DAYS = float(os.environ.get("DIGITIZING_GROUP_WINDOW_DAYS", "30"))
MAX_ATTEMPTS = 3

# Status names shown in the app
NEW = "new"                    # set still settling (more pieces may arrive)
QUEUED = "queued"              # ready for Claude
WORKING = "working"            # Claude is on it
AWAITING_OK = "awaiting_ok"    # lead draft done, waiting for Justin
WAITING = "waiting"            # other pieces, waiting on the lead's OK
APPROVED = "approved"          # lead OK'd
DRAFT_READY = "draft_ready"    # other piece drafted from the approved lead
FAILED = "failed"
CANCELLED = "cancelled"
NOT_NEEDED = "not_needed"      # Claude found nothing to stitch (e.g. print only)

OPEN_STATES = {NEW, QUEUED, WORKING, AWAITING_OK, WAITING, FAILED}

# Lead preference: biggest piece first, so problems show up clearly.
PRODUCT_RANK = (
    "driver", "fairway", "hybrid", "utility", "mallet", "blade", "putter",
    "barrel", "pouch", "tote",
)

SHEET_HEADERS = [
    "Order #", "Company", "Design", "Product", "Due", "Set", "Role",
    "Lead Order", "Status", "Note", "Message", "Attempts", "Created", "Updated",
]
_FIELDS = [
    "order", "company", "design", "product", "due", "groupId", "role",
    "leadOrder", "status", "note", "message", "attempts", "createdAt", "updatedAt",
]


def _now() -> float:
    return time.time()


def _iso(ts: Optional[float]) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat(timespec="seconds")


def _from_iso(value: Any) -> float:
    text = str(value or "").strip()
    if not text:
        return 0.0
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        try:
            return float(text)
        except ValueError:
            return 0.0


def normalize_order(value: Any) -> str:
    text = str(value or "").strip()
    try:
        num = float(text.replace(",", ""))
        if abs(num - round(num)) < 1e-9:
            return str(int(round(num)))
    except ValueError:
        pass
    return text


def set_key(company: Any, design: Any) -> str:
    """Same customer + same design name = one set."""
    def clean(value: Any) -> str:
        return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()

    return f"{clean(company)}|{clean(design)}"


def product_rank(product: Any) -> int:
    text = str(product or "").lower()
    for index, word in enumerate(PRODUCT_RANK):
        if word in text:
            return index
    return len(PRODUCT_RANK)


class DigitizingJobs:
    def __init__(
        self,
        *,
        clock: Callable[[], float] = _now,
        state_path: Optional[Path] = STATE_PATH,
        settle_seconds: float = SETTLE_SECONDS,
        lease_seconds: float = LEASE_SECONDS,
        heartbeat_timeout: float = HEARTBEAT_TIMEOUT,
        group_window_days: float = GROUP_WINDOW_DAYS,
    ) -> None:
        self._clock = clock
        self._state_path = state_path
        self.settle_seconds = float(settle_seconds)
        self.lease_seconds = float(lease_seconds)
        self.heartbeat_timeout = float(heartbeat_timeout)
        self.group_window = float(group_window_days) * 86400.0
        self._lock = threading.RLock()
        self._jobs: Dict[str, dict] = {}
        self._agent = {"seenAt": 0.0, "version": "", "workingOrder": ""}
        self._sheet_writer: Optional[Callable[[List[dict]], None]] = None
        self._loaded = False

    # ── persistence ──────────────────────────────────────────────────────
    def configure_sheet(
        self,
        loader: Optional[Callable[[], Optional[List[dict]]]],
        writer: Optional[Callable[[List[dict]], None]],
    ) -> None:
        """Hook up the Google Sheet mirror. Loader runs once, lazily."""
        self._sheet_loader = loader
        self._sheet_writer = writer

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        rows: Optional[List[dict]] = None
        loader = getattr(self, "_sheet_loader", None)
        if loader:
            try:
                rows = loader()
            except Exception:
                logger.exception("[digitizing-jobs] sheet load failed")
        if rows is None and self._state_path and self._state_path.exists():
            try:
                rows = json.loads(self._state_path.read_text("utf-8")).get("jobs") or []
            except Exception:
                logger.exception("[digitizing-jobs] local cache unreadable")
        for row in rows or []:
            job = self._clean_job(row)
            if job["order"]:
                self._jobs[job["order"]] = job

    def _clean_job(self, row: dict) -> dict:
        job = {key: row.get(key, "") for key in _FIELDS}
        job["order"] = normalize_order(job["order"])
        job["attempts"] = int(float(job.get("attempts") or 0))
        for key in ("createdAt", "updatedAt"):
            value = row.get(key)
            job[key] = float(value) if isinstance(value, (int, float)) else _from_iso(value)
        job["leasedAt"] = float(row.get("leasedAt") or 0) if isinstance(row.get("leasedAt"), (int, float)) else 0.0
        job["setKey"] = set_key(job["company"], job["design"])
        return job

    def _save(self) -> None:
        jobs = sorted(self._jobs.values(), key=lambda j: j["createdAt"])
        if self._state_path:
            try:
                self._state_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self._state_path.with_suffix(".tmp")
                tmp.write_text(json.dumps({"jobs": jobs}, indent=1), "utf-8")
                tmp.replace(self._state_path)
            except Exception:
                logger.exception("[digitizing-jobs] local cache write failed")
        if self._sheet_writer:
            # Only the newest snapshot matters; one writer thread at a time.
            self._pending_sheet = deepcopy(jobs)
            if not getattr(self, "_sheet_busy", False):
                self._sheet_busy = True
                threading.Thread(target=self._flush_sheet, daemon=True).start()

    def _flush_sheet(self) -> None:
        while True:
            with self._lock:
                snapshot = getattr(self, "_pending_sheet", None)
                self._pending_sheet = None
                if snapshot is None:
                    self._sheet_busy = False
                    return
            try:
                self._sheet_writer(snapshot)
            except Exception:
                logger.exception("[digitizing-jobs] sheet write failed")
                with self._lock:
                    if self._pending_sheet is None:
                        self._pending_sheet = snapshot
                time.sleep(15)

    # ── adding orders ────────────────────────────────────────────────────
    def enqueue(
        self,
        order: Any,
        *,
        company: str = "",
        design: str = "",
        product: str = "",
        due: str = "",
        note: str = "",
    ) -> dict:
        order_id = normalize_order(order)
        if not re.fullmatch(r"[A-Za-z0-9_-]+", order_id or ""):
            raise ValueError("Invalid order number")
        with self._lock:
            self._ensure_loaded()
            existing = self._jobs.get(order_id)
            if existing and existing["status"] != CANCELLED:
                return deepcopy(existing)
            now = self._clock()
            key = set_key(company, design)
            job = {
                "order": order_id, "company": company or "", "design": design or "",
                "product": product or "", "due": due or "", "groupId": "",
                "role": "", "leadOrder": "", "status": NEW, "note": note or "",
                "message": "Waiting a few minutes for the rest of the set",
                "attempts": 0, "createdAt": now, "updatedAt": now, "leasedAt": 0.0,
                "setKey": key,
            }
            group = self._recent_group(key, now) if key.strip("|") else None
            if group:
                job["groupId"] = group["groupId"]
                lead = group.get("lead")
                if lead and lead["status"] in (APPROVED, DRAFT_READY):
                    self._make_follower(job, lead["order"], released=True)
                elif lead:
                    self._make_follower(job, lead["order"], released=False)
                # else: set still settling; stays NEW
            else:
                job["groupId"] = f"{key}#{int(now)}" if key.strip("|") else f"solo#{order_id}"
                if not key.strip("|"):
                    # No design name to match on: digitize it on its own.
                    job["role"] = "lead"
                    job["leadOrder"] = order_id
                    job["status"] = QUEUED
                    job["message"] = "Ready for Claude"
            self._jobs[order_id] = job
            self._save()
            return deepcopy(job)

    def _recent_group(self, key: str, now: float) -> Optional[dict]:
        members = [
            j for j in self._jobs.values()
            if j.get("setKey") == key and j["status"] != CANCELLED
            and now - j["createdAt"] <= self.group_window
        ]
        if not members:
            return None
        newest = max(members, key=lambda j: j["createdAt"])
        group_id = newest["groupId"]
        lead = next(
            (j for j in members if j["groupId"] == group_id and j["role"] == "lead"),
            None,
        )
        return {"groupId": group_id, "lead": lead}

    def _make_follower(self, job: dict, lead_order: str, *, released: bool) -> None:
        job["role"] = "follower"
        job["leadOrder"] = lead_order
        if released:
            job["status"] = QUEUED
            job["message"] = f"Building from approved {lead_order}"
        else:
            job["status"] = WAITING
            job["message"] = f"Waiting for your OK on {lead_order}"

    def _settle_groups(self, now: float) -> None:
        """Pick a lead for sets that have stopped growing."""
        groups: Dict[str, List[dict]] = {}
        for job in self._jobs.values():
            if job["status"] == NEW:
                groups.setdefault(job["groupId"], []).append(job)
        changed = False
        for members in groups.values():
            if now - max(j["createdAt"] for j in members) < self.settle_seconds:
                continue
            lead = min(members, key=lambda j: (product_rank(j["product"]), j["createdAt"]))
            lead["role"] = "lead"
            lead["leadOrder"] = lead["order"]
            lead["status"] = QUEUED
            lead["message"] = (
                "Ready for Claude (first piece of the set)" if len(members) > 1
                else "Ready for Claude"
            )
            lead["updatedAt"] = now
            for job in members:
                if job is not lead:
                    self._make_follower(job, lead["order"], released=False)
                    job["updatedAt"] = now
            changed = True
        if changed:
            self._save()

    # ── office computer ──────────────────────────────────────────────────
    def heartbeat(self, version: str = "", working_order: str = "") -> None:
        with self._lock:
            self._ensure_loaded()
            now = self._clock()
            self._agent = {"seenAt": now, "version": str(version or ""), "workingOrder": normalize_order(working_order)}
            job = self._jobs.get(self._agent["workingOrder"])
            if job and job["status"] == WORKING:
                job["leasedAt"] = now  # still alive, keep the lease

    def agent_status(self) -> dict:
        with self._lock:
            seen = self._agent["seenAt"]
            age = self._clock() - seen if seen else None
            return {
                "online": age is not None and age <= self.heartbeat_timeout,
                "lastSeenSecondsAgo": round(age) if age is not None else None,
                "version": self._agent["version"],
                "workingOrder": self._agent["workingOrder"],
            }

    def lease_next(self, version: str = "") -> Optional[dict]:
        with self._lock:
            self._ensure_loaded()
            now = self._clock()
            self._agent["seenAt"] = now
            self._agent["version"] = str(version or self._agent["version"])
            self._settle_groups(now)
            # A crashed session gives its job back after the lease runs out.
            for job in self._jobs.values():
                if job["status"] == WORKING and now - (job.get("leasedAt") or 0) > self.lease_seconds:
                    job["status"] = QUEUED if job["attempts"] < MAX_ATTEMPTS else FAILED
                    job["message"] = "Claude session stopped responding; retrying" if job["status"] == QUEUED else "Stopped responding 3 times"
                    job["updatedAt"] = now
            ready = [j for j in self._jobs.values() if j["status"] == QUEUED]
            if not ready:
                return None
            # Leads first (they unblock whole sets), then by due date, then age.
            ready.sort(key=lambda j: (j["role"] != "lead", _due_sort(j["due"]), j["createdAt"]))
            job = ready[0]
            job["status"] = WORKING
            job["attempts"] = int(job["attempts"]) + 1
            job["leasedAt"] = now
            job["updatedAt"] = now
            job["message"] = "Claude is digitizing"
            self._agent["workingOrder"] = job["order"]
            self._save()
            return self._job_for_agent(job)

    def _job_for_agent(self, job: dict) -> dict:
        set_orders = sorted(
            (j["order"], j["product"]) for j in self._jobs.values()
            if j["groupId"] == job["groupId"] and j["status"] != CANCELLED
        )
        out = deepcopy(job)
        out["setOrders"] = [{"order": o, "product": p} for o, p in set_orders]
        return out

    def finish(self, order: Any, *, ok: bool, message: str = "", not_needed: bool = False) -> Optional[dict]:
        with self._lock:
            self._ensure_loaded()
            job = self._jobs.get(normalize_order(order))
            if not job or job["status"] != WORKING:
                return deepcopy(job) if job else None
            now = self._clock()
            if ok and not_needed:
                job["status"] = NOT_NEEDED
                job["message"] = message or "No digitizing needed"
                if job["role"] == "lead":
                    # Nothing to approve: let the rest of the set go.
                    for other in self._jobs.values():
                        if other["groupId"] == job["groupId"] and other["status"] == WAITING:
                            other["role"] = "lead"
                            other["leadOrder"] = other["order"]
                            other["status"] = NEW
                            other["createdAt"] = min(other["createdAt"], now - self.settle_seconds)
                    self._settle_groups(now)
            elif ok:
                job["status"] = AWAITING_OK if job["role"] == "lead" else DRAFT_READY
                job["message"] = message or (
                    "Draft ready for your OK" if job["role"] == "lead" else "Draft ready"
                )
            else:
                job["status"] = QUEUED if job["attempts"] < MAX_ATTEMPTS else FAILED
                job["message"] = (message or "Claude hit a problem")[:500]
            job["updatedAt"] = now
            if self._agent["workingOrder"] == job["order"]:
                self._agent["workingOrder"] = ""
            self._save()
            return deepcopy(job)

    # ── Justin's buttons ────────────────────────────────────────────────
    def approve(self, order: Any) -> dict:
        """OK the lead: release every other piece in its set."""
        with self._lock:
            self._ensure_loaded()
            job = self._jobs.get(normalize_order(order))
            if not job:
                raise KeyError("Order is not in the digitizing queue")
            if job["role"] != "lead" or job["status"] != AWAITING_OK:
                raise ValueError("Only a first piece waiting for your OK can be approved")
            now = self._clock()
            job["status"] = APPROVED
            job["message"] = "Approved"
            job["updatedAt"] = now
            released = []
            for other in self._jobs.values():
                if other["groupId"] == job["groupId"] and other["status"] == WAITING:
                    self._make_follower(other, job["order"], released=True)
                    other["updatedAt"] = now
                    released.append(other["order"])
            self._save()
            out = deepcopy(job)
            out["released"] = sorted(released)
            return out

    def redo(self, order: Any, note: str = "") -> dict:
        """Send a draft back to Claude with what to change."""
        with self._lock:
            self._ensure_loaded()
            job = self._jobs.get(normalize_order(order))
            if not job:
                raise KeyError("Order is not in the digitizing queue")
            if job["status"] not in (AWAITING_OK, DRAFT_READY, FAILED, APPROVED):
                raise ValueError("That order isn't ready to redo")
            now = self._clock()
            job["status"] = QUEUED
            job["attempts"] = 0
            job["note"] = (note or "").strip()[:2000]
            job["message"] = "Sent back to Claude"
            job["updatedAt"] = now
            self._save()
            return deepcopy(job)

    def retry(self, order: Any) -> dict:
        return self.redo(order, note=(self.get(order) or {}).get("note", ""))

    def cancel(self, order: Any) -> dict:
        with self._lock:
            self._ensure_loaded()
            job = self._jobs.get(normalize_order(order))
            if not job:
                raise KeyError("Order is not in the digitizing queue")
            now = self._clock()
            job["status"] = CANCELLED
            job["message"] = "Removed from queue"
            job["updatedAt"] = now
            # If the lead goes, the next biggest waiting piece takes over.
            if job["role"] == "lead":
                waiting = [
                    j for j in self._jobs.values()
                    if j["groupId"] == job["groupId"] and j["status"] == WAITING
                ]
                if waiting:
                    new_lead = min(waiting, key=lambda j: (product_rank(j["product"]), j["createdAt"]))
                    new_lead["role"] = "lead"
                    new_lead["leadOrder"] = new_lead["order"]
                    new_lead["status"] = QUEUED
                    new_lead["message"] = "Ready for Claude (first piece of the set)"
                    for other in waiting:
                        if other is not new_lead:
                            self._make_follower(other, new_lead["order"], released=False)
            self._save()
            return deepcopy(job)

    # ── reading ─────────────────────────────────────────────────────────
    def get(self, order: Any) -> Optional[dict]:
        with self._lock:
            self._ensure_loaded()
            job = self._jobs.get(normalize_order(order))
            return deepcopy(job) if job else None

    def list(self, include_closed_days: float = 7) -> List[dict]:
        with self._lock:
            self._ensure_loaded()
            now = self._clock()
            self._settle_groups(now)
            cutoff = now - include_closed_days * 86400
            jobs = [
                deepcopy(j) for j in self._jobs.values()
                if j["status"] in OPEN_STATES or j["updatedAt"] >= cutoff
            ]
            jobs.sort(key=lambda j: j["createdAt"], reverse=True)
            for job in jobs:
                job["createdIso"] = _iso(job["createdAt"])
                job["updatedIso"] = _iso(job["updatedAt"])
            return jobs


def _due_sort(due: Any) -> str:
    text = str(due or "").strip()
    match = re.match(r"(\d{1,2})/(\d{1,2})/(\d{2,4})", text)
    if match:
        month, day, year = match.groups()
        year = year if len(year) == 4 else f"20{year}"
        return f"{year}-{int(month):02d}-{int(day):02d}"
    if re.match(r"\d{4}-\d{2}-\d{2}", text):
        return text[:10]
    return "9999-99-99"


# ── Google Sheet mirror ─────────────────────────────────────────────────
def sheet_rows(jobs: List[dict]) -> List[List[str]]:
    rows = [list(SHEET_HEADERS)]
    for job in jobs:
        row = []
        for key in _FIELDS:
            value = job.get(key, "")
            if key in ("createdAt", "updatedAt"):
                value = _iso(value)
            row.append("" if value is None else str(value))
        rows.append(row)
    return rows


def parse_sheet(values: List[List[Any]]) -> List[dict]:
    if not values:
        return []
    header = [str(h).strip() for h in values[0]]
    index = {name: header.index(name) for name in SHEET_HEADERS if name in header}
    jobs = []
    for raw in values[1:]:
        row = {}
        for name, field in zip(SHEET_HEADERS, _FIELDS):
            i = index.get(name)
            row[field] = raw[i] if i is not None and i < len(raw) else ""
        if str(row.get("order") or "").strip():
            jobs.append(row)
    return jobs


def make_sheet_hooks(get_sheets_service: Callable[[], Any], spreadsheet_id: str):
    def _ensure_tab(svc) -> None:
        meta = svc.spreadsheets().get(
            spreadsheetId=spreadsheet_id, fields="sheets.properties.title"
        ).execute()
        titles = {(s.get("properties") or {}).get("title") for s in meta.get("sheets") or []}
        if SHEET_TAB not in titles:
            svc.spreadsheets().batchUpdate(
                spreadsheetId=spreadsheet_id,
                body={"requests": [{"addSheet": {"properties": {"title": SHEET_TAB}}}]},
            ).execute()

    def loader() -> Optional[List[dict]]:
        svc = get_sheets_service()
        _ensure_tab(svc)
        resp = svc.spreadsheets().values().get(
            spreadsheetId=spreadsheet_id, range=f"'{SHEET_TAB}'!A:N"
        ).execute()
        return parse_sheet(resp.get("values") or [])

    def writer(jobs: List[dict]) -> None:
        svc = get_sheets_service()
        _ensure_tab(svc)
        svc.spreadsheets().values().clear(
            spreadsheetId=spreadsheet_id, range=f"'{SHEET_TAB}'!A:N", body={}
        ).execute()
        svc.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id,
            range=f"'{SHEET_TAB}'!A1",
            valueInputOption="RAW",
            body={"values": sheet_rows(jobs)},
        ).execute()

    return loader, writer


jobs = DigitizingJobs()


# ── Email alerts ────────────────────────────────────────────────────────
# Uses the same SMTP settings as the wholesale-signup note.
ALERT_AFTER_SECONDS = float(os.environ.get("DIGITIZING_ALERT_AFTER_SECONDS", "900"))


def _alert_recipient() -> str:
    explicit = (os.environ.get("DIGITIZING_ALERT_EMAIL") or "").strip()
    if explicit:
        return explicit
    try:
        import wholesale_signup_notify

        return wholesale_signup_notify.notify_email() or ""
    except Exception:
        return ""


def send_alert(subject: str, body: str) -> bool:
    to_email = _alert_recipient()
    from_email = (os.environ.get("DESIGN_CONFIRMATION_FROM_EMAIL") or "").strip()
    host = (os.environ.get("SMTP_HOST") or "").strip()
    user = (os.environ.get("SMTP_USER") or "").strip()
    password = (os.environ.get("SMTP_PASSWORD") or "").strip()
    if not (to_email and host and user and password):
        logger.warning("[digitizing-jobs] alert not sent (email not configured): %s", subject)
        return False
    from email.message import EmailMessage
    import smtplib

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = from_email or user
    msg["To"] = to_email
    msg.set_content(body)
    try:
        with smtplib.SMTP(host, int(os.environ.get("SMTP_PORT") or "587"), timeout=30) as server:
            server.starttls()
            server.login(user, password)
            server.sendmail(msg["From"], [to_email], msg.as_string())
        return True
    except Exception:
        logger.exception("[digitizing-jobs] alert email failed")
        return False


class AlertWatcher:
    """Emails once when the office computer goes quiet, and once per first
    piece that's ready for an OK."""

    def __init__(self, queue: DigitizingJobs, send=send_alert, clock=_now) -> None:
        self.queue = queue
        self.send = send
        self.clock = clock
        self.offline_alerted = False
        self.ok_alerted: set = set()
        self.started_at = clock()

    def check(self) -> None:
        status = self.queue.agent_status()
        seen_ago = status.get("lastSeenSecondsAgo")
        if seen_ago is not None and seen_ago > ALERT_AFTER_SECONDS:
            if not self.offline_alerted:
                minutes = int(seen_ago // 60)
                if self.send(
                    "Digitizing computer has gone quiet",
                    f"The office digitizing computer hasn't checked in for {minutes} minutes.\n"
                    "New orders won't be digitized until it's back. Remote in and check that "
                    "it's awake, online and signed in.",
                ):
                    self.offline_alerted = True
        elif seen_ago is not None:
            if self.offline_alerted:
                self.send("Digitizing computer is back", "The office digitizing computer is checking in again.")
            self.offline_alerted = False

        for job in self.queue.list(include_closed_days=0):
            key = f"{job['order']}:{job['updatedAt']}"
            # Only drafts finished since this server started (no repeats on redeploy).
            if (
                job["status"] == AWAITING_OK
                and key not in self.ok_alerted
                and job["updatedAt"] >= self.started_at
            ):
                waiting = [
                    j["order"] for j in self.queue.list(include_closed_days=0)
                    if j["groupId"] == job["groupId"] and j["status"] == WAITING
                ]
                extra = (
                    f"\n{len(waiting)} more piece(s) in this set ({', '.join(waiting)}) start as soon as you OK it."
                    if waiting else ""
                )
                if self.send(
                    f"Ready for your OK: {job['order']} {job['design'] or ''} {job['product'] or ''}".strip(),
                    f"Claude finished the first piece, order {job['order']} "
                    f"({job['company']} {job['design']} {job['product']}).\n"
                    f"Check {job['order']}_draft.EMB in the order folder, then hit Approve or Redo "
                    f"on the Digitizing tab.{extra}",
                ):
                    self.ok_alerted.add(key)


_watcher_started = False


def start_alert_watcher(interval_seconds: float = 120) -> None:
    global _watcher_started
    if _watcher_started:
        return
    _watcher_started = True
    watcher = AlertWatcher(jobs)

    def loop():
        time.sleep(60)
        while True:
            try:
                if jobs._loaded:
                    watcher.check()
            except Exception:
                logger.exception("[digitizing-jobs] alert check failed")
            time.sleep(interval_seconds)

    threading.Thread(target=loop, name="digitizing-alerts", daemon=True).start()
