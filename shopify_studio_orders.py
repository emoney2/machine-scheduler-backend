"""
Website orders for the JR & Co. stock designs (Pinstripe, Camo, Vintage, Saddle, Tie Dye Gator ...).

The product page's color picker puts one hidden line property on each cart line, `_jr_spec`, with the exact
choices: the design, the cover, every part's swatch, the fur and the name. This module turns that into the
Production Orders fields and draws the customer's cover the same way the product page preview does
(the Headcover Studio layers on Netlify, recoloured with the chosen swatches).
"""
import io
import json
import logging
import os
import re
import threading

import requests
from PIL import Image, ImageChops

logger = logging.getLogger(__name__)

SPEC_PROP = "_jr_spec"

# cover key -> Production Orders "Product"
PRODUCT_NAMES = {
    "driver": "Driver Full",
    "fairway": "Fairway Full",
    "hybrid": "Hybrid Full",
    "blade": "Blade",
    "mid-mallet": "Mid Mallet",
    "mallet": "Standard Mallet",
    "center-shaft-mallet": "Center Shafted Mallet",
    "df3-mallet": "DF3 Mallet",
}

LINE_NAMES = {
    "classic": "Classic Leather",
    "gator": "Gator Leather",
    "ostrich": "Ostrich Leather",
    "fur": "Fur",
    "tiedye": "Tie Dye Gator",
}

_THREAD_RE = re.compile(r"stitch|thread|pinstripe", re.I)
_BACK_RE = re.compile(r"back", re.I)

_inv_map = None
_inv_lock = threading.Lock()
_img_cache = {}


def _inventory_map():
    """Swatch id -> exact Material Inventory name (studio_data/swatches/inventory-map.json)."""
    global _inv_map
    with _inv_lock:
        if _inv_map is None:
            path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "studio_data", "swatches", "inventory-map.json")
            try:
                with open(path, encoding="utf-8") as f:
                    _inv_map = {k: v for k, v in json.load(f).items() if isinstance(v, str) and v.strip()}
            except Exception as e:  # pragma: no cover - missing file
                logger.warning("[StudioOrders] inventory map unavailable: %s", e)
                _inv_map = {}
        return _inv_map


def get_spec(line_item):
    """The parsed `_jr_spec` of a Shopify line item, or None."""
    for p in line_item.get("properties") or []:
        if (p.get("name") or "").strip() == SPEC_PROP:
            try:
                spec = json.loads(p.get("value") or "")
                return spec if isinstance(spec, dict) and spec.get("type") else None
            except Exception:
                logger.warning("[StudioOrders] unreadable %s on line %s", SPEC_PROP, line_item.get("id"))
                return None
    return None


def is_studio_line(line_item):
    return any((p.get("name") or "").strip() == SPEC_PROP for p in (line_item.get("properties") or []))


def inventory_name(part):
    """Material Inventory name for a chosen swatch, else '<Colour> <Line>'."""
    if not part:
        return ""
    sid = str(part.get("id") or "")
    mapped = _inventory_map().get(sid)
    if mapped:
        return mapped
    name = str(part.get("name") or "").strip()
    line = LINE_NAMES.get(str(part.get("line") or ""), "")
    if line == "Fur":
        return f"{name} Fur" if name and not name.lower().endswith("fur") else name
    return f"{name} {line}".strip()


def design_name(title):
    """'Pinstripe Leather Putter Cover' -> 'Pinstripe'."""
    t = (title or "").strip()
    return re.sub(r"\s+(leather\s+)?(headcover|putter cover)s?$", "", t, flags=re.I).strip() or t


def order_fields(line_item, spec):
    """
    Production Orders values for one studio line:
      product, design, materials (Material1..5 in order), back_material, fur, shopify_text, summary.
    """
    title = (line_item.get("title") or "").strip()
    cover = str(spec.get("type") or "").strip().lower()
    parts = [p for p in (spec.get("parts") or []) if isinstance(p, dict)]
    leathers = [p for p in parts if not _THREAD_RE.search(f"{p.get('key', '')} {p.get('label', '')}")]
    threads = [p for p in parts if p not in leathers]

    materials = []
    for p in leathers:
        n = inventory_name(p)
        if n and n not in materials:
            materials.append(n)
    back = next((p for p in leathers if _BACK_RE.search(str(p.get("key") or ""))), None)
    back_material = inventory_name(back) if back else (materials[0] if materials else "")

    fur = spec.get("fur") or None
    fur_name = inventory_name(fur) if fur else ""

    nm = spec.get("name") or None
    shopify_text = ""
    if nm and str(nm.get("text") or "").strip():
        thread = (nm.get("thread") or {}).get("name") or ""
        lines = str(nm.get('text')).strip()
        line2 = str(nm.get('text2') or '').strip()
        if line2:
            lines = f"{lines} / {line2}"
        shopify_text = f"{lines} ({nm.get('font') or 'Block'}{', ' + thread + ' thread' if thread else ''})"

    lines = [f"{design_name(title)} {cover.replace('-', ' ').title()}".strip()]
    for p in parts:
        label = p.get("label") or p.get("key") or "Color"
        line = LINE_NAMES.get(str(p.get("line") or ""), "")
        kind = "thread" if p in threads else line
        lines.append(f"{label}: {p.get('name', '')}{' (' + kind + ')' if kind else ''}")
    if fur:
        lines.append(f"Fur: {fur.get('name', '')}")
    if shopify_text:
        lines.append(f"Name: {shopify_text}")
    logo = spec.get("logo") or None
    if isinstance(logo, dict):
        lines.append(f"Logo: {logo.get('url') or 'uploaded, see preview'}")
    if str(spec.get("notes") or "").strip():
        lines.append(f"Customer notes: {str(spec.get('notes')).strip()}")
    return {
        "product": PRODUCT_NAMES.get(cover, cover.replace("-", " ").title()),
        "design": design_name(title),
        "materials": materials[:5],
        "back_material": back_material,
        "fur": fur_name,
        "shopify_text": shopify_text,
        "summary": ". ".join(lines),
    }


def _get_image(url, timeout=20):
    if url in _img_cache:
        return _img_cache[url]
    r = requests.get(url, timeout=timeout, headers={"User-Agent": "JRCo-orders/1.0"})
    r.raise_for_status()
    im = Image.open(io.BytesIO(r.content)).convert("RGB")
    if len(_img_cache) > 200:
        _img_cache.clear()
    _img_cache[url] = im
    return im


def _fill(part, size):
    """A swatch as a flat colour, or its texture tiled at half size (as the product page preview does)."""
    w, h = size
    tex = part.get("tex") if isinstance(part, dict) else None
    if tex:
        try:
            t = _get_image(tex)
            t = t.resize((max(1, t.width // 2), max(1, t.height // 2)), Image.LANCZOS)
            out = Image.new("RGB", size)
            for y in range(0, h, t.height):
                for x in range(0, w, t.width):
                    out.paste(t, (x, y))
            return out
        except Exception as e:
            logger.warning("[StudioOrders] texture %s failed, using colour: %s", tex, e)
    hexv = str((part or {}).get("hex") or "#888888").lstrip("#")
    try:
        rgb = tuple(int(hexv[i:i + 2], 16) for i in (0, 2, 4))
    except Exception:
        rgb = (136, 136, 136)
    return Image.new("RGB", size, rgb)


def render_preview(spec):
    """JPEG bytes of the customer's cover, all sides, or None."""
    # the Headcover Builder sends a picture of the finished cover (logo and name placed by the customer)
    pv = str(spec.get("preview") or "")
    if pv.startswith("https://"):
        try:
            r = requests.get(pv, timeout=20, headers={"User-Agent": "JRCo-orders/1.0"})
            if r.ok and r.content:
                return r.content
        except Exception as e:
            logger.warning("[StudioOrders] builder preview download failed: %s", e)
    base_url = str(spec.get("layers") or "")
    cover = str(spec.get("type") or "")
    if not base_url.startswith("https://") or not cover:
        return None
    try:
        out = _get_image(f"{base_url}{cover}_base.jpg").copy()
        jobs = [(p.get("layer"), p) for p in spec.get("parts") or [] if isinstance(p, dict) and p.get("layer")]
        if spec.get("fur") and spec.get("furLayer"):
            jobs.append((spec["furLayer"], spec["fur"]))
        for layer, part in jobs:
            lay = _get_image(f"{base_url}{cover}_{layer}.jpg")
            out = ImageChops.add(out, ImageChops.multiply(_fill(part, lay.size), lay))
        buf = io.BytesIO()
        out.save(buf, "JPEG", quality=92)
        return buf.getvalue()
    except Exception as e:
        logger.warning("[StudioOrders] preview for %s failed: %s", cover, e)
        return None
