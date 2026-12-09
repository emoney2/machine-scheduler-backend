"""Office-computer doorbell: wakes Claude for each new order.

It asks the scheduler app for the next order to digitize, starts a fresh
Claude session in the agent folder (where CLAUDE.md holds the standing rules),
waits for it, and reports the result. It makes no stitch decisions itself.

Built to run unattended:
- Google Drive not mounted / slow -> waits and retries, never crashes.
- App unreachable -> waits and retries.
- Anything unexpected -> logged, short pause, carries on.
- Windows Task Scheduler restarts it if the process itself dies
  (see install_digitizing_agent.ps1), and starts it at sign-in.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import requests

AGENT_VERSION = "1.0"
LOG = logging.getLogger("digitizing-agent")
SINGLE_INSTANCE_PORT = 47613


def load_config(path: Path) -> dict:
    config = json.loads(path.read_text("utf-8"))
    for key in ("serverUrl", "agentToken", "ordersRoot", "workDir", "claudeCommand"):
        if not config.get(key):
            raise ValueError(f"Missing config value: {key}")
    if str(config["agentToken"]).startswith("REPLACE_WITH_"):
        raise ValueError("Put the agent token in digitizing_agent_config.json")
    return config


def build_prompt(job: dict) -> str:
    order = job["order"]
    lines = [
        f"Digitize order {order} for JR & Co.",
        f"Customer: {job.get('company') or 'unknown'}",
        f"Design: {job.get('design') or 'unknown'}",
        f"Product: {job.get('product') or 'unknown'}",
        f"Due: {job.get('due') or 'not set'}",
        f"Order folder: G:\\My Drive\\Orders\\{order}",
        "",
    ]
    others = [o for o in job.get("setOrders") or [] if o["order"] != order]
    if job.get("role") == "follower":
        lead = job.get("leadOrder")
        lines += [
            f"This piece belongs to a set whose first piece, order {lead}, Justin has APPROVED.",
            f"Build this one from the approved file in G:\\My Drive\\Orders\\{lead}: use "
            f"{lead}.EMB if Justin saved his own corrected version there, otherwise "
            f"{lead}_draft.EMB. Reuse the approved logo exactly (same objects, stitch types "
            "and colours); only change what this product needs: template, size to this "
            "product's proof, placement, centring and tack-down.",
        ]
    else:
        lines.append("This is the FIRST piece of its set. Justin checks it before the rest are made, so get it right.")
        if others:
            lines.append(
                "Other pieces in the set (do NOT digitize them now): "
                + ", ".join(f"{o['order']} {o['product']}" for o in others)
            )
    if job.get("note"):
        lines += ["", f"Justin sent this back with a note. Fix this: {job['note']}"]
    lines += [
        "",
        "Follow CLAUDE.md and LESSONS.md in this folder. When done, write "
        f"results\\{order}.json as described in CLAUDE.md.",
    ]
    return "\n".join(lines)


class Agent:
    def __init__(self, config: dict) -> None:
        self.config = config
        self.base = str(config["serverUrl"]).rstrip("/")
        self.work_dir = Path(config["workDir"])
        self.orders_root = Path(config["ordersRoot"])
        self.poll = max(30.0, float(config.get("pollSeconds") or 60))
        self.max_minutes = float(config.get("maxJobMinutes") or 90)
        self.session = requests.Session()
        self.session.headers.update({
            "X-Digitizing-Agent-Token": str(config["agentToken"]),
            "Content-Type": "application/json",
        })
        self.pending_path = Path(__file__).with_name("pending_results.json")

    # ── talking to the app ──────────────────────────────────────────────
    def ask(self, working_order: str = "") -> dict:
        response = self.session.post(
            f"{self.base}/digitizing-agent/next",
            json={"agentVersion": AGENT_VERSION, "workingOrder": working_order},
            timeout=30,
        )
        response.raise_for_status()
        return response.json() or {}

    def report(self, order: str, result: dict) -> None:
        """Report, keeping it on disk until the app has it (survives restarts)."""
        pending = self._load_pending()
        pending[order] = result
        self._save_pending(pending)
        self.flush_pending()

    def flush_pending(self) -> None:
        pending = self._load_pending()
        for order, result in list(pending.items()):
            try:
                response = self.session.post(
                    f"{self.base}/digitizing-agent/result/{order}", json=result, timeout=30
                )
                if response.status_code in (200, 404):
                    pending.pop(order, None)
                    self._save_pending(pending)
            except requests.RequestException as exc:
                LOG.warning("Couldn't report %s yet: %s", order, exc)
                return

    def _load_pending(self) -> dict:
        try:
            return json.loads(self.pending_path.read_text("utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def _save_pending(self, pending: dict) -> None:
        tmp = self.pending_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(pending, indent=1), "utf-8")
        tmp.replace(self.pending_path)

    # ── checks ───────────────────────────────────────────────────────────
    def drive_ready(self) -> bool:
        try:
            return self.orders_root.is_dir() and (self.work_dir / "CLAUDE.md").is_file()
        except OSError:
            return False

    # ── one job ──────────────────────────────────────────────────────────
    def run_job(self, job: dict) -> dict:
        order = str(job["order"])
        results_dir = self.work_dir / "results"
        results_dir.mkdir(parents=True, exist_ok=True)
        result_file = results_dir / f"{order}.json"
        if result_file.exists():
            result_file.unlink()
        log_dir = Path(__file__).with_name("session_logs")
        log_dir.mkdir(exist_ok=True)
        prompt = build_prompt(job)
        LOG.info("Starting Claude for order %s (%s)", order, job.get("role"))

        stop = threading.Event()

        def keep_alive():
            while not stop.wait(120):
                try:
                    self.ask(working_order=order)
                except Exception as exc:  # keep going even if the app blips
                    LOG.warning("Heartbeat failed: %s", exc)

        beat = threading.Thread(target=keep_alive, daemon=True)
        beat.start()
        try:
            with (log_dir / f"{order}-{int(time.time())}.log").open("w", encoding="utf-8") as log:
                proc = subprocess.run(
                    list(self.config["claudeCommand"]),
                    input=prompt,
                    text=True,
                    cwd=str(self.work_dir),
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    timeout=self.max_minutes * 60,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            exit_code = proc.returncode
        except subprocess.TimeoutExpired:
            return {"ok": False, "message": f"Claude ran past {int(self.max_minutes)} minutes and was stopped"}
        except FileNotFoundError:
            return {"ok": False, "message": "Couldn't start Claude: check claudeCommand in the config"}
        finally:
            stop.set()

        if result_file.exists():
            try:
                result = json.loads(result_file.read_text("utf-8"))
                return {
                    "ok": result.get("ok") is True,
                    "notNeeded": result.get("notNeeded") is True,
                    "message": str(result.get("message") or "")[:500],
                }
            except (json.JSONDecodeError, OSError):
                pass
        # No report written: fall back to looking for the draft.
        draft = self.orders_root / order / f"{order}_draft.EMB"
        if draft.exists():
            return {"ok": True, "message": "Draft saved (Claude didn't leave a note)"}
        return {"ok": False, "message": f"Claude finished (exit {exit_code}) without a draft"}

    # ── main loop ────────────────────────────────────────────────────────
    def run_forever(self) -> None:
        LOG.info("Digitizing agent %s started; app=%s", AGENT_VERSION, self.base)
        drive_warned = False
        while True:
            try:
                self.flush_pending()
                if not self.drive_ready():
                    if not drive_warned:
                        LOG.warning("Google Drive folders not reachable yet; waiting")
                        drive_warned = True
                    # Still check in so the app knows the computer is up, but
                    # say we're busy so no order is handed out.
                    self.ask(working_order="drive-not-ready")
                    time.sleep(self.poll)
                    continue
                drive_warned = False
                job = self.ask().get("job")
                if not job:
                    time.sleep(self.poll)
                    continue
                result = self.run_job(job)
                LOG.info("Order %s: %s", job["order"], result)
                self.report(str(job["order"]), result)
            except requests.RequestException as exc:
                LOG.warning("App unreachable: %s", exc)
                time.sleep(self.poll)
            except Exception:
                LOG.exception("Unexpected error; carrying on")
                time.sleep(self.poll)


def single_instance():
    """Hold a local port so a second copy exits instead of doubling up."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", SINGLE_INSTANCE_PORT))
    except OSError:
        return None
    return sock


def main() -> int:
    parser = argparse.ArgumentParser(description="Office auto-digitizing doorbell")
    parser.add_argument("--config", default=str(Path(__file__).with_name("digitizing_agent_config.json")))
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[
            logging.FileHandler(Path(args.config).with_name("digitizing_agent.log"), encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )
    lock = single_instance()
    if lock is None:
        LOG.info("Another copy is already running; exiting")
        return 0
    config = load_config(Path(args.config))
    os.makedirs(config["workDir"], exist_ok=True)
    Agent(config).run_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
