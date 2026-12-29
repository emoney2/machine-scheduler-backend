"""
Sales reps in the JR & Co. Client Portal (jrclientportal.com).

A rep signs in like a club does (an emailed code, no password) with the address on the Sales Rep tab. Instead of a
club's pages they get their own:

  Designs      the open designs of their customers, as Justin sees them: when it was saved, when the club opened it,
               what the club said. View only (no reminders, no approving). Their design requests sit on top.
  Customers    every customer the rep is on (Directory "Sales Rep" column, or a new club their request brought in),
               filled in by itself. Search, sort and filter only.
  Open orders  their customers' orders that haven't shipped, with how far along each one is.
  Commissions  what's owed and what's coming; the Archive tab has everything already paid.

"+ Request new design" (top of every page): the buyer, the club, what they want and the logos. It makes the club's
design folder in Drive with the files in it, puts a session in the Headcover Studio's Sessions list (the Studio builds
the designs from the logos the first time Justin opens it) and emails Justin. Nothing reaches the club until Justin
saves the designs and emails them, and then the rep is CC'd.

Storage: no new tables. A request is a portal_alerts row (kind "rep_request"); a club that's only in the portal
(not in the Directory yet) keeps its rep as a portal_alerts row (kind "club_rep", newest wins).

Customer routes (signed in rep only, all under /api/portal/rep):
  GET  designs            {designs, requests}
  GET  design/<number>    one design's pictures (view only)
  GET  customers          [...]
  GET  orders             {open: [...]}
  GET  commissions        {current, archive, totals}
  POST upload             multipart "file": staged in Drive -> {id, name, kind}
  POST request            the request form (JSON, the uploaded ids)
Justin's side (admin login): admin/rep-requests, admin/rep-request/<id>[/start|/dismiss], admin/rep-file/<id>,
admin/club-rep (GET ?club=, POST {club, rep}).
"""
from __future__ import annotations

import datetime as _dt
import html
import json
import logging
import re
import threading
import time

log = logging.getLogger("portal")

MAX_UPLOAD_BYTES = 150 * 1024 * 1024   # a layered PSD or a big AI file
MAX_FILES = 20
REQUEST_PRODUCTS = ["Driver", "Fairway", "Hybrid", "Blade", "Mallet", "Mid Mallet", "Center Shaft Mallet", "DF3 Mallet",
                    "Barrel", "Barrel Fairway", "Alignment Stick Cover", "Range Finder Case", "Zipper Pouch", "Valuables Pouch",
                    "Yardage Book Holder", "Scorecard Holder", "Wine Tote", "Needlepoint Belt", "Needlepoint Key Fob",
                    "Printed Towel", "Striped Towel"]
MERGE_DAYS = 60   # a second request for the same club while the first is still open adds to it

# Production stage -> where the order is, for the rep's progress bar
STEPS = ["Ordered", "Cutting", "Embroidery", "Sewing", "Shipped"]
STAGE_STEP = {"": 0, "ordered": 0, "digitizing": 0, "cut": 1, "cutting": 1, "fur": 1, "print": 1, "printing": 1,
              "laser": 1, "embroidery": 2, "sewing": 3, "complete": 4, "completed": 4, "shipped": 4, "done": 4}

LOGO_EXT = re.compile(r"\.(ai|eps|svg|pdf|psd)$", re.I)


def _money(v) -> float:
    try:
        return float(str(v).replace("$", "").replace(",", "").strip() or 0)
    except (TypeError, ValueError):
        return 0.0


def _key(name) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(name or "").lower())


class RepDesk:
    def __init__(self, portal, read_reps=None, commissions=None, set_directory_rep=None, files=None, studio_url=""):
        self.p = portal
        self.read_reps = read_reps                  # -> [{name, email}] (the Sales Rep tab)
        self.read_commissions = commissions         # rep name -> sales_commission.rep_commission_rows(...)
        self.set_directory_rep = set_directory_rep  # (company, rep, overwrite) -> bool
        self.files = files                          # Drive: stage, club_folder, move, read, studio_png, put_draft
        self.studio_url = (studio_url or "https://machineschedule.netlify.app/headcover-studio").rstrip("/")
        self._dir = (0.0, None)
        self._lock = threading.Lock()
        from itsdangerous import URLSafeTimedSerializer
        self.upload_ser = URLSafeTimedSerializer(portal.secret, salt="jrco-rep-upload")

    # ── who is a rep ──
    def reps(self) -> list:
        try:
            return [r for r in (self.read_reps() if self.read_reps else []) if r.get("name")]
        except Exception:
            log.exception("[reps] reading the Sales Rep tab failed")
            return []

    def rep_for_email(self, email):
        e = str(email or "").strip().lower()
        if not e:
            return None
        return next(({"name": r["name"], "email": e} for r in self.reps() if str(r.get("email") or "").lower() == e), None)

    def rep_for(self, m):
        if m and m.get("rep_preview"):   # Justin looking at a rep's portal (read only)
            want = str(m["rep_preview"]).strip().lower()
            r = next((r for r in self.reps() if r["name"].strip().lower() == want), None)
            return {"name": r["name"], "email": r.get("email") or ""} if r else None
        if not m or m.get("preview"):
            return None
        return self.rep_for_email(m.get("email"))

    def email_of(self, rep_name):
        want = str(rep_name or "").strip().lower()
        r = next((r for r in self.reps() if r["name"].strip().lower() == want), None)
        return (r or {}).get("email") or ""

    def require(self, m):
        from portal import PortalError
        rep = self.rep_for(m)
        if not rep:
            raise PortalError("This page is for JR & Co. sales reps.", 403)
        return rep

    # ── which rep a customer has ──
    def _directory(self):
        """(rows, {company: rep}) from the Directory, kept for a minute."""
        at, got = self._dir
        if got is not None and time.time() - at < 60:
            return got
        rows = self.p._directory_rows() if self.p.read_directory else []
        reps = {d["Company Name"]: (d.get("Sales Rep") or "").strip() for d in rows}
        self._dir = (time.time(), (rows, reps))
        return rows, reps

    def _portal_reps(self) -> dict:
        """club id -> rep, for clubs given a rep in the portal (newest wins)."""
        out = {}
        rows = sorted([a for a in self.p.s.find("portal_alerts") if a.get("kind") == "club_rep"],
                      key=lambda a: a.get("created_at") or "")
        for a in rows:
            out[a.get("club_id")] = str((a.get("payload") or {}).get("rep") or "").strip()
        return out

    def directory_company(self, name):
        """The Directory row's company name for a club or Studio name, or None."""
        rows, _ = self._directory()
        from portal import names_match
        exact = next((d["Company Name"] for d in rows if _key(d["Company Name"]) == _key(name)), None)
        return exact or next((d["Company Name"] for d in rows if names_match(d["Company Name"], name)), None)

    def club_rep(self, club=None, name=None) -> dict:
        """{rep, source}: the Directory's rep for the customer wins; else one set in the portal; else none."""
        _, reps = self._directory()
        names = self.p._studio_names(club) if club else []
        if name:
            names = [name] + names
        company = (club or {}).get("directory_company") or next((self.directory_company(n) for n in names if self.directory_company(n)), None)
        if company and reps.get(company):
            return {"rep": reps[company], "source": "directory", "company": company}
        if not club and name:
            club = self.p.club_for_studio(name)
        if club:
            rep = self._portal_reps().get(club["id"])
            if rep:
                return {"rep": rep, "source": "portal", "company": company}
        return {"rep": "", "source": "", "company": company}

    def set_club_rep(self, club, rep, overwrite=True) -> dict:
        """Give a club its rep. A Directory customer gets it in the Directory's Sales Rep column (so its orders carry it);
        a club that's only in the portal keeps it here until it's in the Directory."""
        rep = str(rep or "").strip()
        if not rep or not club:
            return self.club_rep(club)
        company = club.get("directory_company") or self.directory_company(club.get("studio_name") or club.get("name"))
        if company and self.set_directory_rep:
            try:
                if self.set_directory_rep(company, rep, overwrite):
                    self._dir = (0.0, None)
            except Exception:
                log.exception("[reps] couldn't write %s's rep to the Directory", company)
        if self._portal_reps().get(club["id"]) != rep:
            self.p.s.insert("portal_alerts", {"kind": "club_rep", "club_id": club["id"], "member_id": None,
                                              "status": "done", "payload": {"rep": rep}})
        return self.club_rep(club)

    # ── the rep's customers ──
    def companies(self, rep_name) -> list:
        """[{name, row (Directory row or None), club (portal club or None)}] for every customer this rep is on."""
        want = rep_name.strip().lower()
        rows, reps = self._directory()
        clubs = [c for c in self.p.s.find("portal_clubs") if c.get("status") == "approved"]
        out, seen = [], set()
        for d in rows:
            if (reps.get(d["Company Name"]) or "").lower() != want:
                continue
            club = next((c for c in clubs if c.get("directory_company") == d["Company Name"]), None) or \
                next((c for c in clubs if self.p._is_club(tuple(self.p._studio_names(c)), d["Company Name"])), None)
            out.append({"name": d["Company Name"], "row": d, "club": club})
            seen.add(_key(d["Company Name"]))
            if club:
                seen.add(club["id"])
        preps = self._portal_reps()
        for c in clubs:
            if c["id"] in seen or (preps.get(c["id"]) or "").lower() != want:
                continue
            if self.club_rep(c)["source"] == "directory":   # the Directory has someone else on it now
                continue
            out.append({"name": c.get("studio_name") or c["name"], "row": None, "club": c})
        return out

    def _orders_of(self, rep_name, companies):
        """Order rows (portal order table) for the rep's customers, plus any order with this rep on it."""
        want = rep_name.strip().lower()
        names = tuple(n for x in companies for n in ([x["name"]] + (self.p._studio_names(x["club"]) if x["club"] else [])))
        out = []
        for r in self.p._order_table():
            company = str(r.get("company") or "")
            if str(r.get("rep") or "").strip().lower() == want or (names and self.p._is_club(names, company)):
                out.append(r)
        return out

    def customers(self, m) -> list:
        rep = self.require(m)
        comps = self.companies(rep["name"])
        orders = self._orders_of(rep["name"], comps)
        designs = self._designs(rep["name"], comps)
        year = time.strftime("%Y")
        out = []
        for x in comps:
            names = tuple([x["name"]] + (self.p._studio_names(x["club"]) if x["club"] else []))
            mine = [o for o in orders if self.p._is_club(names, str(o.get("company") or ""))]
            seen, lines = set(), []
            for o in mine:   # front and back rows share an order number: count the order once
                n = str(o.get("number") or "").strip()
                if n and n not in seen and not self.p.is_back(o.get("product")):
                    seen.add(n)
                    lines.append(o)
            dates = [d for d in (self._date(o.get("date")) for o in lines) if d]
            open_ = [o for o in lines if not self._done(o)]
            sales = lambda rows: round(sum(self.p._qty(o.get("qty")) * _money(o.get("price")) for o in rows), 2)
            d = x["row"] or {}
            club = x["club"] or {}
            acct = club.get("account") or {}
            g = lambda *ks: next((str(d.get(k) or "").strip() for k in ks if str(d.get(k) or "").strip()), "")
            people = [r for r in self.p._club_people(club)] if club else []
            out.append({
                "name": x["name"],
                "city": g("Shipping City", "City") or club.get("city") or acct.get("city") or "",
                "state": (g("Shipping State", "State") or club.get("state") or acct.get("state") or "").upper()[:2],
                "contact": " ".join(v for v in (g("Contact First Name"), g("Contact Last Name")) if v)
                           or " ".join(v for v in ((people[0].get("first_name") if people else ""), (people[0].get("last_name") if people else "")) if v),
                "email": (g("Contact Email Address").split(",")[0].strip() or (people[0]["email"] if people else "")),
                "phone": g("Phone Number", "Shipping Phone"),
                "lastOrder": max(dates) if dates else None,
                "firstOrder": min(dates) if dates else None,
                "orders": len(lines),
                "openOrders": len(open_),
                "salesThisYear": sales([o for o in lines if (self._date(o.get("date")) or "").startswith(year)]),
                "salesAllTime": sales(lines),
                "openDesigns": len([z for z in designs if self.p._is_club(names, z["company"])]),
                "portalPeople": len(people),
                "isNew": not x["row"],
            })
        out.sort(key=lambda c: c["name"].lower())
        return out

    @staticmethod
    def _date(v):
        from portal import _parse_date
        return _parse_date(v)

    def _done(self, o) -> bool:
        stage = str(o.get("stage") or "").strip().lower()
        qty = self.p._qty(o.get("qty"))
        return stage in self.p.DONE_STAGES or (qty > 0 and self.p._qty(o.get("shipped")) >= qty)

    def orders(self, m) -> dict:
        rep = self.require(m)
        comps = self.companies(rep["name"])
        pics = {}
        for x in comps:   # the same pictures the club sees (3D), when the club has a portal account
            if x["club"]:
                try:
                    for o in self.p._orders_for(x["club"])["open"]:
                        pics[o["number"]] = o.get("imageUrl")
                except Exception:
                    log.exception("[reps] order pictures for %s", x["name"])
        out, seen = [], set()
        for o in self._orders_of(rep["name"], comps):
            n = str(o.get("number") or "").strip()
            if not n or n in seen or self.p.is_back(o.get("product")) or self._done(o):
                continue
            seen.add(n)
            stage = str(o.get("stage") or "").strip()
            step = STAGE_STEP.get(stage.lower(), 1 if stage else 0)
            out.append({
                "number": n, "company": str(o.get("company") or "").strip(),
                "design": self.p.PART_WORDS.sub("", str(o.get("design") or "").strip()),
                "product": self.p.product_label(o.get("product")), "quantity": self.p._qty(o.get("qty")),
                "date": self._date(o.get("date")), "due": self._date(o.get("due")),
                "stage": stage.title() if stage else "Ordered", "step": step, "steps": STEPS,
                "imageUrl": pics.get(n),
            })
        out.sort(key=lambda o: (o["due"] or "9999", o["company"], o["number"]))
        return {"open": out}

    def commissions(self, m) -> dict:
        rep = self.require(m)
        if not self.read_commissions:
            return {"current": [], "archive": [], "totals": {"owed": 0, "coming": 0, "paidThisYear": 0, "paidAllTime": 0}}
        return self.read_commissions(rep["name"])

    # ── designs ──
    def _designs(self, rep_name, companies=None):
        """The open designs (admin view) that belong to this rep: saved for one of their customers, or for a session
        the Studio tagged with this rep (a new club)."""
        want = rep_name.strip().lower()
        companies = self.companies(rep_name) if companies is None else companies
        names = tuple(n for x in companies for n in ([x["name"]] + (self.p._studio_names(x["club"]) if x["club"] else [])))
        club_ids = {x["club"]["id"] for x in companies if x["club"]}
        tagged = {r["number"] for r in (self.p.studio.sessions() if self.p.studio else [])
                  if str(r.get("rep") or "").strip().lower() == want}
        out = []
        for d in self.p.admin_open_designs()["designs"]:
            mine = d["number"] in tagged or (d.get("club") and d["club"]["id"] in club_ids) or \
                (names and self.p._is_club(names, d["company"]))
            if mine:
                out.append(d)
        return out

    def customer(self, m, name) -> dict:
        """One of the rep's customers in full: the card, its open designs and every order (open and shipped)."""
        from portal import PortalError
        rep = self.require(m)
        comps = self.companies(rep["name"])
        want = str(name or "").strip().lower()
        x = next((c for c in comps if c["name"].strip().lower() == want), None)
        if not x:
            raise PortalError("That customer isn't one of yours.", 404)
        card = next((c for c in self.customers(m) if c["name"] == x["name"]), {"name": x["name"]})
        names = tuple([x["name"]] + (self.p._studio_names(x["club"]) if x["club"] else []))
        pics = {}
        if x["club"]:   # the same 3D pictures the club sees
            try:
                got = self.p._orders_for(x["club"])
                for o in (got.get("open") or []) + (got.get("past") or []):
                    pics[str(o.get("number"))] = o.get("imageUrl")
            except Exception:
                log.exception("[reps] order pictures for %s", x["name"])
        orders, seen = [], set()
        for o in self._orders_of(rep["name"], comps):
            if not self.p._is_club(names, str(o.get("company") or "")):
                continue
            n = str(o.get("number") or "").strip()
            if not n or n in seen or self.p.is_back(o.get("product")):
                continue
            seen.add(n)
            done = self._done(o)
            stage = str(o.get("stage") or "").strip()
            qty = self.p._qty(o.get("qty"))
            orders.append({
                "number": n,
                "design": self.p.PART_WORDS.sub("", str(o.get("design") or "").strip()),
                "product": self.p.product_label(o.get("product")), "quantity": qty,
                "shipped": self.p._qty(o.get("shipped")),
                "price": _money(o.get("price")), "total": round(qty * _money(o.get("price")), 2),
                "date": self._date(o.get("date")), "due": self._date(o.get("due")),
                "open": not done, "stage": "Shipped" if done else (stage.title() if stage else "Ordered"),
                "step": STAGE_STEP.get(stage.lower(), 1 if stage else 0), "steps": STEPS,
                "imageUrl": pics.get(n),
            })
        orders.sort(key=lambda o: (o["date"] or "", o["number"]), reverse=True)
        designs = [self._public_design(d) for d in self._designs(rep["name"], comps) if self.p._is_club(names, d["company"])
                   or (d.get("club") and x["club"] and d["club"]["id"] == x["club"]["id"])]
        return {"customer": card, "designs": designs, "orders": orders}

    @staticmethod
    def _public_design(d) -> dict:
        return {
            "number": d["number"], "company": d["company"], "count": d["count"], "sent": d["sent"],
            "status": d["status"], "note": d.get("note") or "", "opens": d["opens"], "lastOpened": d["lastOpened"],
            "lastBy": d.get("lastBy"), "thumbUrl": d.get("thumbUrl"), "onPortal": bool(d.get("club")),
            "log": [{"at": e["at"], "text": e["text"].replace("You saved", "JR & Co. saved")
                     .replace("Sent a reminder", "JR & Co. sent a reminder").replace("Emailed", "JR & Co. emailed")}
                    for e in d.get("log") or []],
        }

    def designs(self, m) -> dict:
        rep = self.require(m)
        comps = self.companies(rep["name"])
        out = []
        for d in self._designs(rep["name"], comps):
            out.append({
                "number": d["number"], "company": d["company"], "count": d["count"], "sent": d["sent"],
                "status": d["status"], "note": d.get("note") or "", "opens": d["opens"], "lastOpened": d["lastOpened"],
                "lastBy": d.get("lastBy"), "thumbUrl": d.get("thumbUrl"), "onPortal": bool(d.get("club")),
                "log": [{"at": e["at"], "text": e["text"].replace("You saved", "JR & Co. saved")
                         .replace("Sent a reminder", "JR & Co. sent a reminder").replace("Emailed", "JR & Co. emailed")}
                        for e in d.get("log") or []],
            })
        return {"designs": out, "requests": self.my_requests(rep["name"])}

    def design(self, m, number) -> dict:
        from portal import PortalError
        rep = self.require(m)
        number = str(number or "").strip()
        if not any(d["number"] == number for d in self._designs(rep["name"])):
            raise PortalError("That design isn't one of your customers'.", 404)
        row = next((r for r in self.p.studio.sessions() if r["number"] == number), None) if self.p.studio else None
        if not row:
            raise PortalError("That design isn't here anymore.", 404)
        club = self.p.club_for_studio(row["club"]) or self.p.studio_company_sent(row["club"])
        pages = self.p._design_pages(club, row) if club else []
        return {"number": number, "company": row["club"],
                "pages": [{"letter": pg["letter"], "name": pg["name"],
                           "products": [{"product": x["product"], "url": x["url"]} for x in pg["products"]]} for pg in pages]}

    # ── design requests ──
    def _requests(self):
        return [a for a in self.p.s.find("portal_alerts") if a.get("kind") == "rep_request"]

    def _public_request(self, a) -> dict:
        p = a.get("payload") or {}
        return {"id": a["id"], "status": a.get("status"), "createdAt": a.get("created_at"), "club": p.get("club"),
                "town": ", ".join(v for v in (p.get("city"), p.get("state")) if v), "buyer": p.get("buyer") or {},
                "products": p.get("products") or [], "quantity": p.get("quantity") or "", "neededBy": p.get("neededBy") or "",
                "colors": p.get("colors") or "", "notes": p.get("notes") or [],
                "files": [{"name": f.get("name"), "kind": f.get("kind")} for f in p.get("files") or []],
                "designNo": p.get("designNo") or "", "rep": p.get("rep") or ""}

    def my_requests(self, rep_name) -> list:
        want = rep_name.strip().lower()
        rows = [a for a in self._requests() if str((a.get("payload") or {}).get("rep") or "").lower() == want
                and a.get("status") in ("open", "started")]
        rows.sort(key=lambda a: a.get("created_at") or "", reverse=True)
        return [self._public_request(a) for a in rows]

    def upload(self, m, filename, mime, data: bytes) -> dict:
        from portal import PortalError
        rep = self.require(m)
        if not data:
            raise PortalError("That file is empty.")
        if len(data) > MAX_UPLOAD_BYTES:
            raise PortalError("That file is too big (150 MB at most). Send a smaller copy, or email it to Justin.")
        if not self.files:
            raise PortalError("Uploads aren't working right now. Try again in a minute.", 503)
        name = re.sub(r'[\\/:*?"<>|]+', " ", str(filename or "file")).strip()[:120] or "file"
        got = self.files.stage(name, mime or "application/octet-stream", data, rep["name"])
        token = self.upload_ser.dumps({"u": got["id"], "r": rep["name"]})
        return {"id": token, "name": name, "size": len(data), "kind": guess_kind(name, mime)}

    def _staged(self, token, rep_name):
        try:
            d = self.upload_ser.loads(token, max_age=3 * 86400)
        except Exception:
            return None
        return d.get("u") if d.get("r") == rep_name else None

    def submit(self, m, body) -> dict:
        from portal import PortalError, clean, norm_email, club_key, STATES, now, parse_iso
        rep = self.require(m)
        first, last = clean(body.get("firstName"), 60), clean(body.get("lastName"), 60)
        email = norm_email(body.get("email"))
        club = clean(body.get("club"), 120)
        city, state = clean(body.get("city"), 80), clean(body.get("state"), 2).upper()
        products = [p for p in (body.get("products") or []) if p in REQUEST_PRODUCTS]
        if not first or not last:
            raise PortalError("Add the buyer's first and last name.")
        if not email:
            raise PortalError("Add the buyer's email address.")
        if not club:
            raise PortalError("Add the club's name.")
        if not city or state not in STATES:
            raise PortalError("Add the club's town and state.")
        if not products:
            raise PortalError("Pick at least one product.")
        files = []
        for f in (body.get("files") or [])[:MAX_FILES]:
            fid = self._staged(str(f.get("id") or ""), rep["name"])
            if not fid:
                raise PortalError("One of the uploads ran out. Remove it and add it again.")
            files.append({"fileId": fid, "name": clean(f.get("name"), 120) or "file",
                          "kind": "picture" if f.get("kind") == "picture" else "logo"})
        note = clean(body.get("notes"), 2000)
        fields = {"quantity": clean(body.get("quantity"), 60), "neededBy": clean(body.get("neededBy"), 80),
                  "colors": clean(body.get("colors"), 300)}
        buyer = {"firstName": first, "lastName": last, "email": email}
        # the same club with a request still open: this one adds to it (one session, one folder)
        with self._lock:
            portal_club, company = self._matched_club(club, city, state)
            keys = {club_key(club), club_key(company or ""), club_key((portal_club or {}).get("name") or "")} - {""}
            since = now() - _dt.timedelta(days=MERGE_DAYS)
            mine = next((a for a in sorted(self._requests(), key=lambda a: a.get("created_at") or "", reverse=True)
                         if a.get("status") in ("open", "started")
                         and {club_key((a.get("payload") or {}).get("club")), club_key((a.get("payload") or {}).get("typedClub"))} & keys
                         and (parse_iso(a.get("created_at")) or now()) >= since), None)
            if mine:
                return self._add_to(mine, rep, buyer, products, fields, note, files)
            return self._new_request(rep, buyer, club, city, state, products, fields, note, files, portal_club, company)

    def _matched_club(self, club, city, state):
        """(portal club or None, Directory company or None) for the name and town the rep typed."""
        c = self.p._portal_match(club, state)
        d = self.p._directory_match(club, city, state)
        return c, (d or {}).get("company") or (c or {}).get("directory_company")

    def _new_request(self, rep, buyer, club, city, state, products, fields, note, files, portal_club, company) -> dict:
        name = (portal_club or {}).get("studio_name") or company or (portal_club or {}).get("name") or club
        current = self.club_rep(portal_club, name)
        folder = self._file_away(name, files)
        payload = {"rep": rep["name"], "repEmail": rep["email"], "club": name, "typedClub": club, "city": city,
                   "state": state, "buyer": buyer, "products": products, **fields,
                   "notes": [{"by": rep["name"], "text": note, "at": self.p_iso()}] if note else [],
                   "files": files, "folder": folder, "existing": bool(company or portal_club),
                   "clubRep": current["rep"], "draftId": ""}
        a = self.p.s.insert("portal_alerts", {"kind": "rep_request", "club_id": (portal_club or {}).get("id"),
                                              "member_id": None, "status": "open", "payload": payload})
        payload["draftId"] = "r" + re.sub(r"[^A-Za-z0-9]", "", str(a["id"]))[:20]
        self._put_draft(a["id"], payload)
        self.p.s.update("portal_alerts", a["id"], {"payload": payload})
        self._tell_justin(a["id"], payload, added=False)
        return {"ok": True, "merged": False, "request": self._public_request({**a, "payload": payload})}

    def _add_to(self, a, rep, buyer, products, fields, note, files) -> dict:
        p = dict(a.get("payload") or {})
        p["products"] = list(dict.fromkeys((p.get("products") or []) + products))
        for k, v in fields.items():
            if v and not p.get(k):
                p[k] = v
        if note:
            p["notes"] = (p.get("notes") or []) + [{"by": rep["name"], "text": note, "at": self.p_iso()}]
        if buyer["email"] != (p.get("buyer") or {}).get("email"):
            p["otherBuyers"] = (p.get("otherBuyers") or []) + [buyer]
        if files:
            more = self._file_away(p.get("club"), files)
            p["folder"] = p.get("folder") or more
            p["files"] = (p.get("files") or []) + files
        self.p.s.update("portal_alerts", a["id"], {"payload": p})
        if a.get("status") == "open" and files:
            self._put_draft(a["id"], p)   # not opened yet: the session gets the new logos too
        self._tell_justin(a["id"], p, added=True, by=rep["name"])
        return {"ok": True, "merged": True, "request": self._public_request({**a, "payload": p})}

    def p_iso(self):
        from portal import iso
        return iso()

    def _file_away(self, club_name, files):
        """The club's design folder (found or made) with the uploads moved into it: logos as 'Logo - <name>', pictures
        as 'Reference - <name>'. -> {id, name, url} or None when Drive is down (the files stay staged)."""
        if not self.files or not files:
            return None
        try:
            folder = self.files.club_folder(club_name)
            for f in files:
                prefix = "Logo" if f["kind"] == "logo" else "Reference"
                self.files.move(f["fileId"], folder["id"], f"{prefix} - {f['name']}")
            return folder
        except Exception:
            log.exception("[reps] filing the request's files for %s failed", club_name)
            return None

    def _put_draft(self, request_id, p):
        """The Studio session waiting in the Sessions list: the club, the rep, the products, the logos. The Studio draws
        the designs from it the first time it's opened."""
        if not self.files:
            return
        logos = [f for f in p.get("files") or [] if f["kind"] == "logo"]
        session = {"v": 1, "name": p["club"], "thumb": None, "createdAt": int(time.time() * 1000), "logo": None,
                   "course": None, "photos": {}, "designs": [],
                   "settings": {"rep": p.get("clubRep") or p["rep"], "products": [x for x in p.get("products") or []],
                                "request": {"id": request_id, "rep": p["rep"], "club": p["club"],
                                            "buyer": p.get("buyer") or {}, "products": p.get("products") or [],
                                            "quantity": p.get("quantity") or "", "neededBy": p.get("neededBy") or "",
                                            "colors": p.get("colors") or "", "notes": p.get("notes") or [],
                                            "logos": [{"id": f["fileId"], "name": f["name"]} for f in logos],
                                            "pictures": [{"id": f["fileId"], "name": f["name"]} for f in p.get("files") or []
                                                         if f["kind"] == "picture"],
                                            "folder": p.get("folder")}}}
        try:
            self.files.put_draft(p["draftId"], p["club"], json.dumps(session), int(time.time() * 1000))
        except Exception:
            log.exception("[reps] the Studio session for request %s wasn't made", request_id)

    def _tell_justin(self, request_id, p, added=False, by=""):
        from portal import para, button
        if not self.p.admin_email:
            return
        b = p.get("buyer") or {}
        link = f"{self.studio_url}?request={request_id}"
        rows = [("Club", f"{p.get('club')} ({', '.join(v for v in (p.get('city'), p.get('state')) if v)})"),
                ("Buyer", f"{b.get('firstName', '')} {b.get('lastName', '')}, {b.get('email', '')}"),
                ("Products", ", ".join(p.get("products") or [])),
                ("Rough quantity", p.get("quantity") or ""), ("Needed by", p.get("neededBy") or ""),
                ("Colors", p.get("colors") or ""),
                ("Notes", " / ".join(n["text"] for n in p.get("notes") or [])),
                ("Files", ", ".join(f"{f['name']} ({f['kind']})" for f in p.get("files") or []) or "none")]
        if p.get("existing"):
            rows.append(("Customer", "Already a customer" + (f", rep: {p['clubRep']}" if p.get("clubRep") else ", no rep on it")
                         + ("" if not p.get("clubRep") or p["clubRep"] == p["rep"] else f". {p['rep']} won't be put on it unless you change it.")))
        table = "".join(f'<tr><td style="padding:4px 12px 4px 0;color:#666;vertical-align:top">{html.escape(k)}</td>'
                        f'<td style="padding:4px 0">{html.escape(str(v))}</td></tr>' for k, v in rows if v)
        folder = p.get("folder") or {}
        inner = (para(f"{html.escape(by or p['rep'])} {'added to the' if added else 'sent a new'} design request for "
                      f"<b>{html.escape(p['club'])}</b>." + (" The session is ready in the Studio." if not added else ""))
                 + f'<table style="font-size:14px;border-collapse:collapse;margin:0 0 16px">{table}</table>'
                 + button(link, "Open in the Studio")
                 + (button(folder["url"], "Design folder", dark=False) if folder.get("url") else ""))
        text = "\n".join(f"{k}: {v}" for k, v in rows if v) + f"\n\nOpen in the Studio: {link}"
        subject = f"{'More for the' if added else 'New'} design request from {by or p['rep']}: {p['club']}"
        try:
            self.p.mail(self.p.admin_email, subject, "Design request" if not added else "Design request updated", inner, text)
        except Exception:
            log.exception("[reps] request email to Justin failed")

    # ── Justin's side ──
    def admin_requests(self) -> list:
        rows = [a for a in self._requests() if a.get("status") in ("open", "started")]
        rows.sort(key=lambda a: a.get("created_at") or "", reverse=True)
        return [{**self._public_request(a), "draftId": (a.get("payload") or {}).get("draftId") or ""} for a in rows]

    def admin_request(self, request_id) -> dict:
        from portal import PortalError
        a = self.p.s.get("portal_alerts", id=request_id)
        if not a or a.get("kind") != "rep_request":
            raise PortalError("That request isn't here anymore.", 404)
        p = a.get("payload") or {}
        out = self._public_request(a)
        out["draftId"] = p.get("draftId") or ""
        out["clubRep"] = p.get("clubRep") or ""
        out["folder"] = p.get("folder")
        out["logos"] = [{"id": f["fileId"], "name": f["name"]} for f in p.get("files") or [] if f["kind"] == "logo"]
        out["pictures"] = [{"id": f["fileId"], "name": f["name"]} for f in p.get("files") or [] if f["kind"] == "picture"]
        return out

    def start(self, request_id, session_id="") -> dict:
        """Justin opened the request in the Studio: the club is set up in the portal with the buyer on it (not emailed;
        they get the designs email when Justin sends it), and a new club gets the rep."""
        from portal import PortalError
        a = self.p.s.get("portal_alerts", id=request_id)
        if not a or a.get("kind") != "rep_request":
            raise PortalError("That request isn't here anymore.", 404)
        p = dict(a.get("payload") or {})
        club = self.p.club_for_studio(p["club"]) or self.p.studio_company_sent(p["club"])
        if not club:
            raise PortalError("The club name on that request is too short.")
        if not club.get("city") and p.get("city"):
            club = self.p.s.update("portal_clubs", club["id"], {"city": p["city"], "state": p.get("state")}) or club
        if not self.club_rep(club)["rep"]:
            self.set_club_rep(club, p["rep"], overwrite=False)
        b = p.get("buyer") or {}
        try:
            self.p.admin_add_person(club["id"], b.get("firstName"), b.get("lastName"), b.get("email"))
        except PortalError as e:   # on another club: Justin sees the note in the Studio (already on this one is fine)
            if "already on this club" not in str(e):
                p["buyerNote"] = str(e)
        p["sessionId"] = session_id or p.get("draftId")
        status = "done" if a.get("status") == "done" else "started"   # reopened after it was saved: stays done
        self.p.s.update("portal_alerts", a["id"], {"status": status, "club_id": club["id"], "payload": p})
        return {"club": {"id": club["id"], "name": club["name"]}, "rep": self.club_rep(club)["rep"],
                "buyerNote": p.get("buyerNote") or ""}

    def dismiss(self, request_id) -> dict:
        a = self.p.s.get("portal_alerts", id=request_id)
        if a and a.get("kind") == "rep_request":
            self.p.s.update("portal_alerts", a["id"], {"status": "dismissed"})
        return {"ok": True}

    def studio_saved(self, name, rep, number, request_id=""):
        """A Studio session was saved to the customer: its rep goes on the club, and its request becomes that design."""
        club = self.p.club_for_studio(name) or self.p.studio_company_sent(name)
        if club and rep:
            have = self.club_rep(club)
            if have["rep"] != rep:
                self.set_club_rep(club, rep, overwrite=True)
        if request_id:
            a = self.p.s.get("portal_alerts", id=request_id)
            if a and a.get("kind") == "rep_request":
                p = dict(a.get("payload") or {})
                p["designNo"] = number
                self.p.s.update("portal_alerts", a["id"], {"status": "done", "payload": p})

    def rep_file(self, file_id, studio=False):
        """(bytes, mime, name) of a request's file for the Studio: studio=True gives a PNG it can read (AI and PDF are
        turned into pictures; None when it can't be)."""
        from portal import PortalError
        if not self.files:
            raise PortalError("Drive isn't connected.", 503)
        allowed = {f["fileId"] for a in self._requests() for f in (a.get("payload") or {}).get("files") or []}
        if file_id not in allowed:
            raise PortalError("Not found.", 404)
        if studio:
            got = self.files.studio_png(file_id)
            if not got:
                raise PortalError("That file can't be opened as a picture here. It's in the club's design folder.", 415)
            mime = ("image/jpeg" if got[:3] == b"\xff\xd8\xff" else "image/gif" if got[:4] == b"GIF8"
                    else "image/webp" if got[:4] == b"RIFF" else "image/png" if got[:4] == b"\x89PNG" else "image/svg+xml")
            return got, mime, "logo"
        data, mime, name = self.files.read(file_id)
        return data, mime, name


def guess_kind(name, mime) -> str:
    """'logo' or 'picture' for a file nobody has sorted yet: vector files are logos; photos (camera names) are pictures."""
    n = str(name or "").lower()
    if LOGO_EXT.search(n) or "logo" in n or "crest" in n:
        return "logo"
    if re.search(r"(^img_|^dsc|^pxl_|photo|^image\d|screenshot|\.heic$)", n):
        return "picture"
    return "logo"


def register_routes(bp, *, desk, portal, current_member, handle, handle_unlocked, ok, body, login_required, request,
                    PortalError):
    """Adds the rep routes to the portal's blueprint (called from portal.register_routes)."""
    from flask import Response

    @bp.route("/api/portal/rep/designs", methods=["GET"])
    @handle
    def rep_designs():
        return ok(desk.designs(current_member()))

    @bp.route("/api/portal/rep/design/<number>", methods=["GET"])
    @handle
    def rep_design(number):
        return ok(desk.design(current_member(), number))

    @bp.route("/api/portal/rep/customers", methods=["GET"])
    @handle
    def rep_customers():
        return ok({"customers": desk.customers(current_member())})

    @bp.route("/api/portal/rep/customer", methods=["GET"])
    @handle
    def rep_customer():
        return ok(desk.customer(current_member(), request.args.get("name")))

    @bp.route("/api/portal/rep/orders", methods=["GET"])
    @handle
    def rep_orders():
        return ok(desk.orders(current_member()))

    @bp.route("/api/portal/rep/commissions", methods=["GET"])
    @handle
    def rep_commissions():
        return ok(desk.commissions(current_member()))

    @bp.route("/api/portal/rep/upload", methods=["POST"])
    @handle_unlocked
    def rep_upload():
        m = current_member()
        f = request.files.get("file")
        if not f:
            raise PortalError("Pick a file.")
        return ok(desk.upload(m, f.filename, f.mimetype, f.read()))

    @bp.route("/api/portal/rep/request", methods=["POST"])
    @handle
    def rep_request():
        return ok(desk.submit(current_member(), body()))

    @bp.route("/api/portal/admin/rep-requests", methods=["GET"])
    @login_required
    @handle
    def admin_rep_requests():
        return ok({"requests": desk.admin_requests()})

    @bp.route("/api/portal/admin/rep-request/<rid>", methods=["GET"])
    @login_required
    @handle
    def admin_rep_request(rid):
        return ok({"request": desk.admin_request(rid)})

    @bp.route("/api/portal/admin/rep-request/<rid>/start", methods=["POST"])
    @login_required
    @handle
    def admin_rep_request_start(rid):
        return ok(desk.start(rid, str(body().get("sessionId") or "")))

    @bp.route("/api/portal/admin/rep-request/<rid>/dismiss", methods=["POST"])
    @login_required
    @handle
    def admin_rep_request_dismiss(rid):
        return ok(desk.dismiss(rid))

    @bp.route("/api/portal/admin/rep-file/<fid>", methods=["GET"])
    @login_required
    def admin_rep_file(fid):
        try:
            data, mime, name = desk.rep_file(fid, studio=request.args.get("studio") == "1")
        except PortalError as e:
            return {"ok": False, "error": str(e)}, e.status
        except Exception:
            log.exception("[reps] rep file %s", fid)
            return {"ok": False, "error": "That file couldn't be read."}, 500
        return Response(data, mimetype=mime, headers={"Cache-Control": "private, max-age=600"})

    @bp.route("/api/portal/admin/club-rep", methods=["GET", "POST"])
    @login_required
    @handle
    def admin_club_rep():
        if request.method == "POST":
            b = body()
            club = portal.club_for_studio(b.get("club")) or portal.studio_company_sent(b.get("club"))
            if not club:
                raise PortalError("Add the company name.")
            return ok(desk.set_club_rep(club, b.get("rep"), overwrite=True))
        name = str(request.args.get("club") or "").strip()
        club = portal.club_for_studio(name) if name else None
        return ok({**desk.club_rep(club, name), "reps": [r["name"] for r in desk.reps()]})
