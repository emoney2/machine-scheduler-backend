"""Rack labels for materials, and the phone screen their QR codes open.

A label belongs to the material, not to a shelf. Its QR code opens /m/<slug> in
the shop app, where stock is received or a physical count is entered. Both write
to the same Material Log as the Inventory page.
"""

from __future__ import annotations

import io
import re
import threading
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from flask import jsonify, request
from reportlab.graphics import renderPDF
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib.units import inch
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

APP_URL = "https://machineschedule.netlify.app"
PAGE_W, PAGE_H = 4 * inch, 6 * inch          # the shop's 4x6 shipping labels
LABEL_W, LABEL_H = 3.5 * inch, 2 * inch      # a business card magnet
PER_PAGE = 3
MAX_LABELS = 30
MAX_COPIES = 6

# Material Inventory holds the supplier's names. The shop's own names go in big on
# the label: {line: {inventory name: shop name}}.
_NAMES = {
    "Classic leather": {
        "Luscious Sweet Pink": "Soft Pink", "Luscious Salmon": "Salmon",
        "Luscious Rosebud": "Rose", "Luscious Grenadine": "Fuchsia",
        "Luscious Paisley Purple": "Light Purple", "Luscious Purple": "Purple",
        "Wow Navy": "Navy Blue", "Luscious Streaking Blue": "Flag Blue",
        "Luscious Royal Blue": "Deep Royal Blue", "Luscious Sea Salt": "Light Blue",
        "Luscious Sky Blue": "Sky Blue", "Luscious Power Blue": "Powder Blue",
        "Luscious Tiffany": "Robins Egg", "Luscious Cool Aqua": "Tiffany",
        "Luscious Capri": "Seafoam", "Luscious Pine": "Pine",
        "Luscious Military Green": "Military Green", "Luscious Perfect Lawn": "Kelly Green",
        "Luscious Olive Wool": "Olive", "Luscious Scuba Green": "Citron",
        "Luscious Sunburst": "Yellow", "Luscious Yellow (Banana)": "Golden Yellow",
        "Luscious Corallo": "Peach", "Wow Mango": "Orange",
        "Luscious Harris Orange": "Burnt Orange", "Luscious Rust": "Rust",
        "Luscious Original Red": "Red", "Luscious Red Berry": "Bright Red",
        "Luscious Bone": "Bone", "Luscious Almond": "Tan", "Luscious Camel": "Camel",
        "Luscious Sand Stone": "Light Brown", "Luscious Cocoa": "Dark Brown",
        "Luscious Chocolate": "Cocoa", "Luscious Taupe": "Taupe",
        "Luscious Wedgewood": "Medium Grey", "Caprone Pumas": "Light Grey",
        "Wow Black": "Black", "Luscious White": "White",
    },
    "Distressed leather": {
        "Cheyenne Trail Dust": "Sand", "Cheyenne Terra-Cotta": "Brown",
        "Cheyenne Stirrup": "Chestnut", "Cheyenne Slicker": "Dark Brown",
        "Cheyenne Decoy": "Olive", "Cheyenne Fresh Cut": "Forest Green",
        "Cheyenne Watering Hole": "Navy Blue", "Cheyenne Long Rifle": "Slate Grey",
        "Cheyenne Gray Hoss": "Charcoal", "Cheyenne Black Rock": "Black",
    },
    "Gator leather": {
        "Mucca Croco Creme": "Cream", "Mucca Croco Perfect Lawn": "Kelly Green",
        "Mucca Croco Navy": "Navy Blue", "Mucca Croco Sea Salt": "Light Blue",
        "Mucca Croco White": "White", "Mucca Croco Slate": "Dark Grey",
        "Mucca Croco Black": "Black", "Mini Africana Pink": "Pink",
        "Mini Africana Orange": "Orange", "Mini Africana Red": "Red",
        "Mini Africana Iris": "Denim", "Mini Africana Leaf Green": "Dark Green",
        "Mini Africana Yellow": "Yellow", "Mini Africana Cognac": "Cognac",
        "Mini Africana Brown": "Brown", "Mini Africana Gray": "Light Grey",
    },
    "Metallic gator leather": {
        "Metallic Mucca Gold": "Gold", "Metallic Mucca Silver": "Silver",
        "Metallic Mucca Steel": "Steel", "Metallic Mucca Copper": "Copper",
    },
    "Split-tone gator leather": {
        "2 Tone Deep Croco Brown Navy": "Navy & Brown",
        "2 Tone Deep Croco Bronze": "Brown & Copper",
        "2 Tone Deep Croco Brown Orange": "Brown & Caramel",
        "2 Tone Deep Croco Coffee Brown": "Black & Brown",
        "2 Tone Deep Croco Gray Brown": "Brown & Blue",
        "2 Tone Deep Croco Ocean Black": "Black & Charcoal",
        "2 Tone Deep Croco Beige Black": "Black & Grey",
        "2 Tone Deep Croco Black/Lime": "Black & Lime",
        "2 Tone Deep Croco Platinum": "Grey",
    },
    "Rustic gator leather": {
        "Authentic Barcelona Black": "Black", "Authentic Barcelona Brown": "Brown",
        "Authentic Barcelona Cognac": "Cognac",
    },
    "Metallic leather": {
        "Jackpot Steel": "Steel", "Jackpot Silver": "Silver",
        "Jackpot Gold": "Gold", "Jackpot Copper": "Copper",
    },
    "Ostrich leather": {
        "Rustic Ostrich California Nut": "Tan", "Rustic Ostrich Black": "Black",
        "Rustic Ostrich Brown": "Brown", "Rustic Ostrich Cognac": "Light Brown",
    },
}


def _key(value) -> str:
    return " ".join(str(value or "").strip().casefold().split())


_LOOKUP = {
    _key(stock): (line, shop)
    for line, pairs in _NAMES.items()
    for stock, shop in pairs.items()
}


def slug(name) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(name or "").casefold()).strip("-")


def describe(name, unit="", vendor="") -> dict:
    """What the label and the phone screen call a material."""
    name = " ".join(str(name or "").split())
    hit = _LOOKUP.get(_key(name))
    if hit:
        line, title = hit
        note = f"Supplier: {name}" if _key(title) != _key(name) else ""
    else:
        line, title = ("Fur" if _key(name).endswith(" fur") else "Material"), name
        note = f"From: {vendor}" if str(vendor or "").strip(" ?") else ""
    return {"name": name, "slug": slug(name), "title": title, "line": line,
            "note": note, "unit": str(unit or "").strip()}


def _num(value) -> float:
    try:
        return float(str(value).replace(",", "").strip() or 0)
    except (TypeError, ValueError):
        return 0.0


def _rows_as_dicts(rows) -> list:
    """Like dict(zip()), but the first of two headers that share a name wins."""
    if not rows:
        return []
    heads = [_key(h) for h in rows[0]]
    out = []
    for raw in rows[1:]:
        row = {}
        for i, head in enumerate(heads):
            if head and head not in row:
                row[head] = raw[i] if i < len(raw) else ""
        out.append(row)
    return out


def materials_from_inventory(rows) -> list:
    out, seen = [], set()
    for row in _rows_as_dicts(rows):
        name = str(row.get("materials") or row.get("material") or "").strip()
        if not name or _key(name) in seen:
            continue
        seen.add(_key(name))
        item = describe(name, row.get("unit"), row.get("vendor"))
        item["inventory"] = round(_num(row.get("inventory")), 2)
        item["onOrder"] = round(_num(row.get("on order")), 2)
        out.append(item)
    return out


def _when(value) -> str:
    if isinstance(value, (int, float)) and value > 0:
        return (datetime(1899, 12, 30) + timedelta(days=float(value))).strftime("%m/%d/%Y")
    return str(value or "").split(" ")[0]


def open_orders(log_rows, name) -> list:
    """Material Log rows still marked Ordered for one material, oldest first."""
    out = []
    for i, r in enumerate(log_rows[1:], start=2):
        r = list(r) + [""] * (9 - len(r))
        if _key(r[5]) == _key(name) and _key(r[7]) == "in" and _key(r[8]) == "ordered":
            out.append({"row": i, "quantity": round(_num(r[6]), 2), "date": _when(r[0])})
    return out


# ── the printed label ────────────────────────────────────────────────────────
def _two_lines(text) -> list:
    words = text.split()
    if len(words) < 2:
        return [text]
    cut = min(range(1, len(words)),
              key=lambda i: max(len(" ".join(words[:i])), len(" ".join(words[i:]))))
    return [" ".join(words[:cut]), " ".join(words[cut:])]


def _fit(text, font, size, width, least=7.0) -> float:
    while size > least and stringWidth(text, font, size) > width:
        size -= 0.5
    return size


def _draw_text(c, x, y, text, font, size, width):
    c.setFont(font, _fit(text, font, size, width))
    c.drawString(x, y, text)


def _draw_label(c, x, y, item):
    c.saveState()
    c.setDash(2, 3)
    c.setLineWidth(0.4)
    c.rect(x, y, LABEL_W, LABEL_H)                       # cut line
    c.restoreState()

    size = 1.3 * inch
    qr = QrCodeWidget(f"{APP_URL}/m/{item['slug']}", barLevel="M", barBorder=2)
    x0, y0, x1, y1 = qr.getBounds()
    box = Drawing(size, size, transform=[size / (x1 - x0), 0, 0, size / (y1 - y0), 0, 0])
    box.add(qr)
    renderPDF.draw(box, c, x + 0.06 * inch, y + 0.35 * inch)

    tx, width = x + 1.42 * inch, 1.98 * inch
    _draw_text(c, tx, y + 1.62 * inch, item["line"].upper(), "Helvetica-Bold", 10, width)
    c.setLineWidth(1)
    c.line(tx, y + 1.53 * inch, tx + width, y + 1.53 * inch)

    title = item["title"]
    lines = [title] if stringWidth(title, "Helvetica-Bold", 22) <= width else _two_lines(title)
    size = min(_fit(t, "Helvetica-Bold", 28 if len(lines) == 1 else 22, width) for t in lines)
    base = y + (0.95 if len(lines) == 1 else 1.13) * inch
    c.setFont("Helvetica-Bold", size)
    for t in lines:
        c.drawString(tx, base, t)
        base -= size * 1.05
    if item.get("note"):
        _draw_text(c, tx, y + 0.42 * inch, item["note"], "Helvetica", 10, width)
    c.setFont("Helvetica", 7.5)
    c.drawString(tx, y + 0.2 * inch, "Scan to receive or count")


def label_page(items) -> bytes:
    """One 4x6 page with up to three labels, to cut apart along the dashes."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(PAGE_W, PAGE_H))
    c.setTitle("Material labels")
    for i, item in enumerate(items[:PER_PAGE]):
        _draw_label(c, (PAGE_W - LABEL_W) / 2, PAGE_H - (i + 1) * LABEL_H, item)
    c.save()
    return buf.getvalue()


def label_pages(items, copies=1) -> list:
    labels = [it for it in items for _ in range(copies)]
    return [label_page(labels[i:i + PER_PAGE]) for i in range(0, len(labels), PER_PAGE)]


# ── routes ───────────────────────────────────────────────────────────────────
def register_routes(app, *, login_required, sheets, spreadsheet_id, sheet_lock,
                    send_to_printer, after_write, logger):
    done, done_lock = {}, threading.Lock()

    def read(*ranges):
        got = sheets().spreadsheets().values().batchGet(
            spreadsheetId=spreadsheet_id, ranges=list(ranges),
            valueRenderOption="UNFORMATTED_VALUE").execute().get("valueRanges", [])
        return [(got[i].get("values") if i < len(got) else None) or [] for i in range(len(ranges))]

    def find(rows, wanted):
        return next((m for m in materials_from_inventory(rows) if m["slug"] == slug(wanted)), None)

    def fail(message, status):
        return jsonify({"error": message}), status

    @app.route("/api/material-labels", methods=["GET"], endpoint="material_labels_list")
    @login_required
    def list_materials():
        rows, = read("Material Inventory!A1:J")
        return jsonify(materials_from_inventory(rows))

    @app.route("/api/material-labels/<key>", methods=["GET"], endpoint="material_labels_one")
    @login_required
    def one_material(key):
        inv, log = read("Material Inventory!A1:J", "Material Log!A1:I")
        item = find(inv, key)
        if not item:
            return fail("That material isn't in Material Inventory. It may have been renamed.", 404)
        item["orders"] = open_orders(log, item["name"])
        r = jsonify(item)
        r.headers["Cache-Control"] = "no-store"
        return r

    @app.route("/api/material-labels/<key>/receive", methods=["POST"],
               endpoint="material_labels_receive")
    @login_required
    def receive(key):
        data = request.get_json(silent=True) or {}
        try:
            qty = float(str(data.get("quantity")).replace(",", "").strip())
        except ValueError:
            return fail("Enter how much came in.", 400)
        if not 0 < qty < 1_000_000:
            return fail("Enter an amount above zero.", 400)
        ticket = str(data.get("requestId") or "")[:64]
        try:
            with sheet_lock(timeout=60):
                with done_lock:
                    for old in [k for k, t in done.items() if time.time() - t > 3600]:
                        done.pop(old, None)
                    if ticket and ticket in done:      # the phone sent it twice
                        return jsonify({"ok": True, "repeat": True})
                inv, log = read("Material Inventory!A1:J", "Material Log!A1:I")
                item = find(inv, key)
                if not item:
                    return fail("That material isn't in Material Inventory.", 404)
                now = datetime.now(ZoneInfo("America/New_York")).strftime("%m/%d/%Y %H:%M:%S")
                values = sheets().spreadsheets().values()
                new_rows = []
                row = data.get("row")
                if row:
                    order = next((o for o in open_orders(log, item["name"])
                                  if str(o["row"]) == str(row)), None)
                    if not order or ("ordered" in data and
                                     abs(_num(data["ordered"]) - order["quantity"]) > 0.01):
                        return fail("That order changed since you opened this. "
                                    "Check it and try again.", 409)
                    left = round(order["quantity"] - qty, 2)
                    values.batchUpdate(spreadsheetId=spreadsheet_id, body={
                        "valueInputOption": "USER_ENTERED",
                        "data": [
                            {"range": f"Material Log!A{order['row']}", "values": [[now]]},
                            {"range": f"Material Log!G{order['row']}", "values": [[qty]]},
                            {"range": f"Material Log!I{order['row']}", "values": [["Received"]]},
                        ]}).execute()
                    if left > 0 and data.get("restComing"):
                        new_rows.append([now, "RESTOCK", "", "", "", item["name"], left,
                                         "IN", "Ordered"])
                else:
                    new_rows.append([now, "", "", "", "", item["name"], qty, "IN", "Received"])
                if ticket:
                    with done_lock:
                        done[ticket] = time.time()
                if new_rows:
                    try:
                        values.append(
                            spreadsheetId=spreadsheet_id, range="Material Log!A2:I",
                            valueInputOption="USER_ENTERED", insertDataOption="INSERT_ROWS",
                            body={"values": new_rows},
                        ).execute()
                    except Exception:
                        if not row:            # nothing was written, so a retry may go ahead
                            with done_lock:
                                done.pop(ticket, None)
                        raise
        except TimeoutError:
            return fail("Inventory is busy. Please try again.", 503)
        except Exception:
            logger.exception("[MaterialLabels] receive failed")
            return fail("It may not have saved. Check the amount before you try again.", 500)
        after_write(item["name"])
        return jsonify({"ok": True})

    @app.route("/api/material-labels/print", methods=["POST"], endpoint="material_labels_print")
    @login_required
    def print_labels():
        data = request.get_json(silent=True) or {}
        wanted = [slug(k) for k in (data.get("materials") or []) if slug(k)]
        try:
            copies = max(1, min(MAX_COPIES, int(data.get("copies") or 1)))
        except (TypeError, ValueError):
            copies = 1
        if not wanted:
            return fail("Pick at least one material.", 400)
        if len(wanted) * copies > MAX_LABELS:
            return fail(f"Print up to {MAX_LABELS} labels at a time.", 400)
        try:
            rows, = read("Material Inventory!A1:J")
            have = {m["slug"]: m for m in materials_from_inventory(rows)}
            missing = [k for k in wanted if k not in have]
            if missing:
                return fail("Not in Material Inventory: " + ", ".join(missing), 404)
            pages = label_pages([have[k] for k in wanted], copies)
            stamp = datetime.now(ZoneInfo("America/New_York")).strftime("%Y%m%d-%H%M%S-%f")
            # one file a page, like the shipping labels this printer already gets
            for i, page in enumerate(pages, 1):
                send_to_printer(f"material-label-{stamp}-{i:02d}.pdf", page)
        except Exception:
            logger.exception("[MaterialLabels] print failed")
            return fail("The labels didn't all reach the printer folder.", 502)
        return jsonify({"ok": True, "labels": len(wanted) * copies, "pages": len(pages)})
