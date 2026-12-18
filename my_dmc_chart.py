"""JR & Co.'s own DMC chart: the screen color he gave each DMC number, built as he goes.

The printed DMC charts never matched his real threads on screen, so the Studio starts from an empty chart.
Each time he numbers the colors of an AI needlepoint logo, those colors are saved here under their DMC
numbers, and from then on that number shows (and the AI pre-fills it) in his color.

Stored as one small JSON file in the Supabase "portal-logos" bucket, so every device sees the same chart.
The full DMC list in data/dmc_floss.json is used only for names (type 310, get "Black"), never for color."""

from __future__ import annotations

import json
import logging
import re
import threading
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger(__name__)

BUCKET = "portal-logos"
PATH = "needlepoint/my-dmc-chart.json"
_CATALOG = Path(__file__).resolve().parent / "data" / "dmc_floss.json"
_HEX = re.compile(r"^#?([0-9a-fA-F]{6})$")


@lru_cache(maxsize=1)
def dmc_names() -> dict[str, str]:
    """Every DMC number with its name (no colors), keyed by the number in upper case."""
    try:
        raw = json.loads(_CATALOG.read_text(encoding="utf-8"))
        return {str(c["code"]).strip().upper(): str(c.get("name") or "").strip()
                for c in raw.get("colors", []) if c.get("code")}
    except Exception:
        logger.exception("[my-dmc] couldn't read the DMC names")
        return {}


def clean_code(code) -> str:
    s = str(code or "").strip()
    s = re.sub(r"^dmc\s*", "", s, flags=re.I).strip()
    if s.lower() in ("ecru",):
        return "Ecru"
    if s.lower() in ("blanc", "white"):
        return "BLANC"
    return s.upper()


def clean_hex(h) -> str | None:
    m = _HEX.match(str(h or "").strip())
    return f"#{m.group(1).upper()}" if m else None


class MyChart:
    def __init__(self, supabase=None):
        self.sb = supabase
        self.lock = threading.Lock()
        self.threads: dict[str, dict] | None = None   # code -> {code, name, hex, updated}

    def _read(self) -> dict[str, dict]:
        if not self.sb:
            return {}
        try:
            data = self.sb.storage.from_(BUCKET).download(PATH)
        except Exception as e:
            if re.search(r"not.?found|404|does not exist", str(e), re.I):
                return {}   # nothing saved yet
            raise RuntimeError("the DMC chart couldn't be read") from e
        try:
            body = json.loads(data.decode("utf-8"))
        except Exception as e:
            logger.exception("[my-dmc] the saved chart couldn't be read")
            raise RuntimeError("the DMC chart couldn't be read") from e   # never treated as empty, so never saved over
        rows = body.get("threads", [])
        got = {r["code"]: r for r in rows if r.get("code") and r.get("hex")}
        if not body.get("checkedSince"):
            # the checked mark (Dec 18 2026) came after the chart: every thread already on it is one Justin saved
            # himself, so they all start checked; threads added from now on start unchecked
            for r in got.values():
                r["checked"] = True
            self._backfilled = True
        return got

    def _write(self):
        if not self.sb:
            return
        body = json.dumps({"checkedSince": "2026-12-18", "threads": sorted(self.threads.values(), key=lambda r: r["code"])}, indent=1).encode("utf-8")
        self.sb.storage.from_(BUCKET).upload(PATH, body, {"content-type": "application/json", "upsert": "true"})

    def _fresh(self):
        """Always the chart as saved online, so every device and every server worker sees the same one."""
        if self.sb:
            try:
                self.threads = self._read()
            except Exception:
                if self.threads is None:
                    raise   # never save over the chart without having read it
                logger.warning("[my-dmc] reading the chart failed; using the last copy read")
        elif self.threads is None:
            self.threads = {}

    def all(self) -> list[dict]:
        with self.lock:
            self._fresh()
            if getattr(self, "_backfilled", False) and self.threads:
                self._backfilled = False
                try:
                    self._write()
                except Exception:
                    logger.exception("[my-dmc] saving the first checked marks failed")
            return sorted(self.threads.values(), key=lambda r: r["code"])

    def save(self, rows) -> list[dict]:
        """Add or update threads: [{code, hex, name?, checked?}]. Returns the whole chart.
        A thread keeps its "checked" mark (Justin compared it with his real thread) while its color stays the
        same; a new color takes the mark off until he checks it again."""
        names = dmc_names()
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.lock:
            self._fresh()
            for r in rows or []:
                code, hx = clean_code(r.get("code")), clean_hex(r.get("hex"))
                if not code or not hx:
                    continue
                old = self.threads.get(code) or {}
                name = str(r.get("name") or "").strip() or old.get("name") or names.get(code.upper(), "")
                checked = bool(old.get("checked")) and old.get("hex") == hx
                if "checked" in r:
                    checked = bool(r.get("checked"))
                self.threads[code] = {"code": code, "name": name, "hex": hx, "updated": now, "checked": checked}
            self._write()
            return sorted(self.threads.values(), key=lambda r: r["code"])

    def set_checked(self, code, checked: bool) -> list[dict]:
        code = clean_code(code)
        with self.lock:
            self._fresh()
            t = self.threads.get(code)
            if t is not None:
                t["checked"] = bool(checked)
                t["checkedAt"] = datetime.now(timezone.utc).isoformat(timespec="seconds") if checked else None
                self._write()
            return sorted(self.threads.values(), key=lambda r: r["code"])

    def remove(self, code) -> list[dict]:
        code = clean_code(code)
        with self.lock:
            self._fresh()
            if self.threads.pop(code, None) is not None:
                self._write()
            return sorted(self.threads.values(), key=lambda r: r["code"])


_chart = MyChart()


def init(supabase=None) -> MyChart:
    global _chart
    _chart = MyChart(supabase)
    return _chart


def chart() -> MyChart:
    return _chart
