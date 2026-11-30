"""Second try for club sites that turned the plain logo finder away (bot protection, scripts).

Runs as its own process so the browser never shares the web server's event loop.
Input on stdin: JSON list of {"domain", "page"?}. Output on stdout: one JSON line per club,
the same result find_logo gives, with the logo bytes base64 encoded.

    python club_logo_browser.py < clubs.json
"""
import base64
import json
import sys
from urllib.parse import urlparse

import club_logos as cl


class Resp:
    def __init__(self, status, body, url, is_text):
        self.status_code = status
        self.content = body
        self.text = body.decode("utf-8", "replace") if is_text else ""
        self.url = url


class BrowserSession:
    """Looks like requests.Session to find_logo: pages load in a real browser, images come
    through the same browser context (same cookies), so protected sites treat them alike."""

    def __init__(self, context):
        self.ctx = context
        self.page = context.new_page()

    def get(self, url, timeout=12, allow_redirects=True, headers=None):
        path = urlparse(url).path.lower()
        is_page = path in ("", "/") or not path.rsplit("/", 1)[-1].count(".")
        try:
            if is_page:
                r = self.page.goto(url, wait_until="domcontentloaded", timeout=timeout * 2000)
                self.page.wait_for_timeout(1500)  # let challenge pages and lazy headers finish
                html = self.page.content().encode()
                return Resp(r.status if r else 200, html, self.page.url, True)
            r = self.ctx.request.get(url, timeout=timeout * 1000)
            ctype = (r.headers or {}).get("content-type", "")
            return Resp(r.status, r.body(), r.url, "text" in ctype or "html" in ctype)
        except Exception:
            return Resp(599, b"", url, False)


def main():
    from playwright.sync_api import sync_playwright

    clubs = json.load(sys.stdin)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        for entry in clubs:
            context = browser.new_context(user_agent=cl.UA, viewport={"width": 1366, "height": 900})
            try:
                res = cl.find_logo(entry["domain"], BrowserSession(context), url=entry.get("page"))
            except Exception as exc:
                res = {"domain": entry["domain"], "state": "error", "error": str(exc)[:200]}
            finally:
                context.close()
            if res.get("data") is not None:
                res["data"] = base64.b64encode(res["data"]).decode()
            res["domain"] = entry["domain"]
            sys.stdout.write(json.dumps(res) + "\n")
            sys.stdout.flush()
        browser.close()


if __name__ == "__main__":
    main()
