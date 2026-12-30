"""Logo to needlepoint: the AI charts a club logo onto a blank stitch grid, then every square is snapped to the
grid and to real DMC threads, so the Needlepoint Studio opens a draft that only needs touching up.

How it works:
  1. the logo is flattened on white, trimmed and shrunk (the AI only needs a reference);
  2. a blank chart is drawn at the product's size (belt: 22 rows; key fob: 17 columns);
  3. OpenAI's image model gets the logo and the blank chart and returns 3 charted drafts (low quality is plenty,
     since every square is re-read here: about a penny each);
  4. each draft is read square by square on the chart we drew, its colors merged to a few and matched to DMC.

Needs OPENAI_NEEDLEPOINT_KEY (or OPENAI_API_KEY) on the server."""

from __future__ import annotations

import base64
import io
import logging
import math
import os
from collections import Counter

import requests
from PIL import Image, ImageDraw

logger = logging.getLogger(__name__)

MODEL = os.environ.get("OPENAI_NEEDLEPOINT_MODEL", "gpt-image-2")
OPTIONS = 3
MAX_COLORS = 6
BELT_MAX_COLS = 150   # a belt is 704 long; a wordmark 12 tall needs well over 100
PREFILL_DIST = 12   # how close (Lab) a draft color must be to a thread on the shop's chart to pre-fill its number


class NeedlepointAIError(Exception):
    pass


def api_key() -> str:
    return (os.environ.get("OPENAI_NEEDLEPOINT_KEY") or os.environ.get("OPENAI_API_KEY") or "").strip()


# ── colors ──
def _lab(rgb):
    def lin(c):
        c = c / 255.0
        return ((c + 0.055) / 1.055) ** 2.4 if c > 0.04045 else c / 12.92
    r, g, b = (lin(v) for v in rgb)
    x = (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    z = (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883
    f = [v ** (1 / 3) if v > 0.008856 else 7.787 * v + 16 / 116 for v in (x, y, z)]
    return (116 * f[1] - 16, 500 * (f[0] - f[1]), 200 * (f[1] - f[2]))


def _dist(a, b):
    return math.sqrt(sum((p - q) ** 2 for p, q in zip(a, b)))


# ── input logo ──
def prepare_logo(raw: bytes) -> tuple[bytes, float]:
    """Logo flattened on white, trimmed, at most 320px. Returns (png bytes, width/height)."""
    im = Image.open(io.BytesIO(raw))
    im.load()
    im = im.convert("RGBA")
    flat = Image.new("RGB", im.size, (255, 255, 255))
    flat.paste(im, mask=im.split()[3])
    gray = flat.convert("L").point(lambda v: 255 if v < 235 else 0)
    box = gray.getbbox()
    if not box:
        raise NeedlepointAIError("That logo looks blank.")
    flat = flat.crop(box)
    flat.thumbnail((320, 320))
    out = io.BytesIO()
    flat.save(out, "PNG", optimize=True)
    return out.getvalue(), flat.width / max(1, flat.height)


def grid_size(product: str, aspect: float, rows: int | None = None) -> tuple[int, int]:
    """(rows, cols) of the blank chart for this product."""
    # rows given (the Studio's "Squares tall"): that many tall, as wide as the logo's shape needs
    if product == "headcover":   # a needlepoint logo sewn on a headcover: 38 stitches wide (2"), as tall as it needs
        if rows:
            r = max(6, min(90, int(rows)))
            return r, max(6, min(38, int(round(r * aspect))))   # never wider than the 2" logo grid
        cols = 38
        r = int(round(cols / max(aspect, 0.25)))
        return max(10, min(90, r)), cols
    if product == "key-fob":
        if rows:
            r = max(6, min(40, int(rows)))
            return r, max(6, min(21, int(round((r - 2) * aspect))))
        cols = 17
        r = int(round(cols / max(aspect, 0.2))) + 2
        return max(10, min(40, r)), cols
    r = max(6, min(24, int(rows or 22)))
    c = int(round(r * aspect)) + 2
    return r, max(10, min(BELT_MAX_COLS, c))   # a long wordmark keeps its real proportions (it used to be squeezed into 70)


def blank_chart(rows: int, cols: int):
    w, h = (1536, 1024) if cols >= rows else (1024, 1536)
    cell = int(min(w / cols, h / rows))
    ox, oy = (w - cell * cols) // 2, (h - cell * rows) // 2
    im = Image.new("RGB", (w, h), (255, 255, 255))
    d = ImageDraw.Draw(im)
    for i in range(cols + 1):
        d.line([(ox + i * cell, oy), (ox + i * cell, oy + rows * cell)], fill=(187, 187, 187), width=2)
    for j in range(rows + 1):
        d.line([(ox, oy + j * cell), (ox + cols * cell, oy + j * cell)], fill=(187, 187, 187), width=2)
    out = io.BytesIO()
    im.save(out, "PNG", optimize=True)
    return out.getvalue(), {"w": w, "h": h, "cell": cell, "ox": ox, "oy": oy, "rows": rows, "cols": cols}


def prompt_for(rows: int, cols: int, product: str) -> str:
    what = {"key-fob": "key fob", "headcover": "needlepoint logo sewn onto a golf headcover (the logo only, no background patch)"}.get(product, "belt")
    return (
        f"Image 1 is a golf club logo. Image 2 is a blank needlepoint chart: a grid of exactly {cols} columns by "
        f"{rows} rows of squares. Chart the logo onto this grid the way a needlepoint designer charts a {what}: "
        "fill whole squares only, one flat color per square, keep the grid lines and the grid size exactly as given, "
        "do not add or remove rows or columns, and leave unused squares white. "
        "Leave the outermost ring of squares white so the whole logo is inside the grid, nothing cut off at any edge, "
        f"and make the logo as large as it can be inside that border. Use the logo's own colors, at most {MAX_COLORS - 1} of them. "
        "Make it bold and readable at this small size: solid shapes, strokes one or two squares thick and always "
        "connected, smooth stepped curves, simplify tiny details to a few squares, and drop thin outer rings or "
        "badges around the logo. Keep any letters clearly readable. Keep the logo's real proportions: never stretch or "
        "squash it, and give each letter its true width. Anything symmetrical in the logo (round letters like O, letters "
        "like A, H, M, T, V, circles, crests) must be exactly symmetrical, square for square."
    )


# ── the AI ──
def ask_ai(logo_png: bytes, chart_png: bytes, prompt: str, size: str) -> list[bytes]:
    key = api_key()
    if not key:
        raise NeedlepointAIError("Logo drawing isn't set up on the server yet.")
    files = [
        ("image[]", ("logo.png", logo_png, "image/png")),
        ("image[]", ("chart.png", chart_png, "image/png")),
    ]
    data = {"model": MODEL, "prompt": prompt, "n": str(OPTIONS), "quality": "low", "size": size}
    try:
        r = requests.post("https://api.openai.com/v1/images/edits", headers={"Authorization": f"Bearer {key}"},
                          data=data, files=files, timeout=180)
    except requests.RequestException as e:
        raise NeedlepointAIError("The drawing didn't come back. Try again in a moment.") from e
    j = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code != 200:
        msg = (j.get("error") or {}).get("message") if isinstance(j, dict) else None
        logger.warning("[needlepoint-ai] OpenAI %s: %s", r.status_code, msg)
        if r.status_code == 429:
            raise NeedlepointAIError("Logo drawing hit its monthly limit or is busy. Try again later.")
        raise NeedlepointAIError("That logo couldn't be drawn. Try again.")
    return [base64.b64decode(d["b64_json"]) for d in j.get("data", []) if d.get("b64_json")]


# ── reading a draft back, square by square ──
def _is_bg(p):
    r, g, b = p[:3]
    return max(r, g, b) - min(r, g, b) < 25 and r > 150   # white paper or grey grid line


def read_chart(png: bytes, geo: dict, coverage: float = 0.4):
    """Grid of averaged colors (or None) read from the AI's chart."""
    im = Image.open(io.BytesIO(png)).convert("RGB")
    sx, sy = im.width / geo["w"], im.height / geo["h"]
    px = im.load()
    cell, inset = geo["cell"], geo["cell"] * 0.15
    grid = []
    for rr in range(geo["rows"]):
        row = []
        for cc in range(geo["cols"]):
            xa = int((geo["ox"] + cc * cell + inset) * sx); xb = int((geo["ox"] + (cc + 1) * cell - inset) * sx)
            ya = int((geo["oy"] + rr * cell + inset) * sy); yb = int((geo["oy"] + (rr + 1) * cell - inset) * sy)
            step = max(1, (xb - xa) // 8)
            buckets, tot, fg = {}, 0, 0
            for y in range(ya, yb, step):
                for x in range(xa, xb, step):
                    if not (0 <= x < im.width and 0 <= y < im.height):
                        continue
                    p = px[x, y]
                    tot += 1
                    if _is_bg(p):
                        continue
                    fg += 1
                    k = (p[0] >> 5, p[1] >> 5, p[2] >> 5)
                    s = buckets.setdefault(k, [0, 0, 0, 0])
                    s[0] += p[0]; s[1] += p[1]; s[2] += p[2]; s[3] += 1
            if not tot or fg / tot < coverage:
                row.append(None)
                continue
            s = max(buckets.values(), key=lambda v: v[3])
            row.append((s[0] / s[3], s[1] / s[3], s[2] / s[3]))
        grid.append(row)
    return grid


def drop_background(grid, tol: float = 16.0):
    """The AI sometimes tints the empty squares (cream paper, grey, the belt colour) instead of leaving them white,
    so every square reads as a stitch and the logo comes back as one solid block. The outer ring is meant to be
    empty: if most of it is one colour, clear that colour."""
    h, w = len(grid), len(grid[0]) if grid else 0
    if h < 3 or w < 3:
        return grid
    ring = [(y, x) for y in range(h) for x in range(w) if y in (0, h - 1) or x in (0, w - 1)]
    filled = [grid[y][x] for y, x in ring if grid[y][x]]
    if len(filled) < len(ring) * 0.5:
        return grid
    labs = [_lab(c) for c in filled]
    best = max(labs, key=lambda a: sum(1 for b in labs if _dist(a, b) < tol))
    if sum(1 for b in labs if _dist(best, b) < tol) < len(ring) * 0.5:
        return grid
    # the tint is "unused square", so it goes everywhere (the counters inside letters too), not just round the edge
    return [[None if (c and _dist(_lab(c), best) < tol) else c for c in row] for row in grid]


def to_dmc(grid, chart):
    """Merge the draft's colors to a few, pre-number those on the shop's chart; returns (cells, palette) trimmed to the logo."""
    counts = Counter(c for row in grid for c in row if c)
    if not counts:
        return None
    # merge near colors, most used first
    groups = []   # [lab, rgb_sum, n]
    for rgb, n in counts.most_common():
        lab = _lab(rgb)
        for g in groups:
            if _dist(g[0], lab) < 14:
                g[1] = [a + b * n for a, b in zip(g[1], rgb)]; g[2] += n
                break
        else:
            groups.append([lab, [v * n for v in rgb], n])
    groups.sort(key=lambda g: -g[2])
    groups = [g for g in groups if g[2] >= 2] or groups[:1]
    keep = groups[:MAX_COLORS]
    centers = [[v / g[2] for v in g[1]] for g in keep]
    clabs = [_lab(c) for c in centers]
    # the shop's own chart: a color close to a thread already numbered comes pre-filled with that number
    # (in his color); anything else comes back un-numbered, in the draft's own color, to be numbered.
    mine = []
    for t in chart or []:
        try:
            n = int(str(t["hex"]).lstrip("#"), 16)
            mine.append((_lab(((n >> 16) & 255, (n >> 8) & 255, n & 255)), t))
        except Exception:
            continue
    palette, index_of, gi = [], {}, []
    for k, cl in enumerate(clabs):
        best = min(mine, key=lambda m: _dist(m[0], cl)) if mine else None
        if best and _dist(best[0], cl) < PREFILL_DIST:
            t = best[1]
            key = "dmc:" + str(t["code"])
            entry = {"code": t["code"], "name": t.get("name", ""), "hex": t["hex"], "numbered": True}
        else:
            r, g, b = (max(0, min(255, round(v))) for v in centers[k])
            key = f"new:{k}"
            entry = {"code": None, "name": "", "hex": f"#{r:02X}{g:02X}{b:02X}", "numbered": False}
        if key not in index_of:   # two groups can land on the same thread
            index_of[key] = len(palette)
            palette.append(entry)
        gi.append(index_of[key])
    cells = []
    for row in grid:
        out = []
        for c in row:
            if not c:
                out.append(-1)
                continue
            lab = _lab(c)
            k = min(range(len(clabs)), key=lambda i: _dist(clabs[i], lab))
            out.append(gi[k])
        cells.append(out)
    # lone stitches of a color with no same-color neighbour and mostly empty around: drop them
    h, w = len(cells), len(cells[0])
    for y in range(h):
        for x in range(w):
            v = cells[y][x]
            if v < 0:
                continue
            n8 = [cells[yy][xx] for yy in range(y - 1, y + 2) for xx in range(x - 1, x + 2)
                  if (yy, xx) != (y, x) and 0 <= yy < h and 0 <= xx < w]
            if not any(n >= 0 for n in n8):
                cells[y][x] = -1
    ys = [y for y in range(h) if any(v >= 0 for v in cells[y])]
    xs = [x for x in range(w) if any(cells[y][x] >= 0 for y in range(h))]
    if not ys:
        return None
    cells = [row[xs[0]:xs[-1] + 1] for row in cells[ys[0]:ys[-1] + 1]]
    return cells, palette


# ── a draft made by code: the logo's exact shape, no AI ──
def exact_draft(raw: bytes, rows: int, cols: int, coverage: float = 0.4):
    """The logo laid on the grid by measuring how much of each square it covers: true proportions, nothing redrawn.
    Grid of colors (or None), rows x cols, with an empty ring round the edge, like the AI's charts."""
    im = Image.open(io.BytesIO(raw)); im.load(); im = im.convert("RGBA")
    flat = Image.new("RGB", im.size, (255, 255, 255)); flat.paste(im, mask=im.split()[3])
    box = flat.convert("L").point(lambda v: 255 if v < 235 else 0).getbbox()
    if not box:
        return None
    flat = flat.crop(box)
    flat.thumbnail((1600, 1600))
    a = flat.width / max(1, flat.height)
    ih, iw = rows - 2, cols - 2
    if iw / ih > a:
        gh, gw = ih, max(1, round(ih * a))
    else:
        gw, gh = iw, max(1, round(iw / a))
    from PIL import ImageChops, ImageFilter
    # ink = anything clearly off the white background; its colors come from the ink alone
    ink = flat.convert("L").point(lambda v: 255 if v < 215 else 0)
    q = flat.quantize(colors=MAX_COLORS, method=Image.Quantize.MEDIANCUT)
    pal = q.getpalette()[: MAX_COLORS * 3]
    counts = {}
    qa, ia = q.load(), ink.load()
    step = max(1, int((flat.width * flat.height / 200000) ** 0.5))
    for y in range(0, flat.height, step):
        for x in range(0, flat.width, step):
            if ia[x, y]:
                counts[qa[x, y]] = counts.get(qa[x, y], 0) + 1
    total = sum(counts.values())
    if not total:
        return None
    inks = [k for k, v in counts.items() if v >= total * 0.02]
    # the soft light edge around dark shapes isn't a color of its own: a near-white color is kept only if it is a
    # real part of the logo (a good share of the ink), not just anti-aliasing
    light = lambda k: min(pal[k * 3: k * 3 + 3]) > 190
    inks = [k for k in inks if not light(k) or counts[k] >= total * 0.15] or inks
    # a color that is just a darker color faded toward white (the soft edge of a letter) joins that color
    col = lambda k: pal[k * 3: k * 3 + 3]
    def faded_from(k):
        a = col(k)
        for j in sorted(inks, key=lambda j: -counts[j]):
            if j == k or sum(col(j)) >= sum(a):
                continue
            c = col(j)
            ts = [(a[i] - c[i]) / (255 - c[i]) for i in range(3) if 255 - c[i] > 20]
            if ts and 0 < min(ts) and max(ts) < 1 and max(ts) - min(ts) < 0.18:
                return j
        return None
    parent = {k: faded_from(k) for k in inks}
    if any(v is not None for v in parent.values()):
        def root(k):
            seen = set()
            while parent.get(k) is not None and k not in seen:
                seen.add(k); k = parent[k]
            return k
        group = {}
        for k in inks:
            group.setdefault(root(k), []).append(k)
    else:
        group = {k: [k] for k in inks}
    # thin strokes (serifs, hairlines) would fall between squares and vanish: the ink is thickened by about a
    # third of a square to decide which squares get a stitch; each square's color comes from the ink as it is
    cellpx = flat.width / gw
    rad = max(1, int(round(cellpx * 0.3)))
    size = rad * 2 + 1
    fat = ink.filter(ImageFilter.MaxFilter(size)) if size >= 3 else ink
    fill = fat.resize((gw, gh), Image.BOX).load()
    raw_l, fat_l = {}, {}
    for k, members in group.items():
        m = ImageChops.multiply(q.point(lambda v, ms=tuple(members): 255 if v in ms else 0, "L"), ink)
        raw_l[k] = m.resize((gw, gh), Image.BOX).load()
        fat_l[k] = (m.filter(ImageFilter.MaxFilter(size)) if size >= 3 else m).resize((gw, gh), Image.BOX).load()
    ox, oy = (cols - gw) // 2, (rows - gh) // 2
    grid = [[None] * cols for _ in range(rows)]
    for y in range(gh):
        for x in range(gw):
            if fill[x, y] / 255 < coverage:
                continue
            cov = {k: raw_l[k][x, y] for k in group}
            if max(cov.values()) == 0:
                cov = {k: fat_l[k][x, y] for k in group}
            k = max(cov, key=cov.get)
            grid[oy + y][ox + x] = tuple(pal[k * 3: k * 3 + 3])
    return grid


def symmetrize(cells):
    """Shapes that are nearly symmetrical (an O, an A, a circle, a crest) made exactly symmetrical, left to right
    and top to bottom: each separate shape is checked on its own, and so is the whole logo."""
    h, w = len(cells), len(cells[0]) if cells else 0
    if not h or not w:
        return cells
    out = [row[:] for row in cells]

    def even_out(pts, x0, x1, y0, y1, need=0.9):
        S = set(pts)
        for axis in ("lr", "tb"):
            mirror = (lambda p: (p[0], x0 + x1 - p[1])) if axis == "lr" else (lambda p: (y0 + y1 - p[0], p[1]))
            both = sum(1 for p in S if mirror(p) in S)
            if len(S) < 6 or both / len(S) < need or both == len(S):
                continue
            for p in list(S):
                m = mirror(p)
                if m not in S and 0 <= m[0] < h and 0 <= m[1] < w:
                    if out[m[0]][m[1]] < 0:
                        out[m[0]][m[1]] = out[p[0]][p[1]]
                    S.add(m)
        return S

    seen = [[False] * w for _ in range(h)]
    for sy in range(h):
        for sx in range(w):
            if seen[sy][sx] or out[sy][sx] < 0:
                continue
            stack, pts = [(sy, sx)], []
            seen[sy][sx] = True
            while stack:
                y, x = stack.pop(); pts.append((y, x))
                for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):   # touching sides only, so letters stay apart
                    yy, xx = y + dy, x + dx
                    if 0 <= yy < h and 0 <= xx < w and not seen[yy][xx] and out[yy][xx] >= 0:
                        seen[yy][xx] = True; stack.append((yy, xx))
            ys = [p[0] for p in pts]; xs = [p[1] for p in pts]
            even_out(pts, min(xs), max(xs), min(ys), max(ys))
    allp = [(y, x) for y in range(h) for x in range(w) if out[y][x] >= 0]
    if allp:
        ys = [p[0] for p in allp]; xs = [p[1] for p in allp]
        even_out(allp, min(xs), max(xs), min(ys), max(ys), need=0.93)
    return out


def make_drafts(raw_logo: bytes, product: str = "belt", rows: int | None = None, chart=None) -> dict:
    product = product if product in ("key-fob", "headcover") else "belt"
    logo_png, aspect = prepare_logo(raw_logo)
    r, c = grid_size(product, aspect, rows)
    chart_png, geo = blank_chart(r + 2, c + 2)   # a spare square all round: a logo that runs to the edge isn't cut off
    size = f"{geo['w']}x{geo['h']}"
    images = ask_ai(logo_png, chart_png, prompt_for(r + 2, c + 2, product), size)
    if chart is None:
        import my_dmc_chart
        try:
            chart = my_dmc_chart.chart().all()   # may be empty: then every color comes back to be numbered
        except Exception:
            chart = []
    options = []
    # first: the exact shape, made by code (true proportions, nothing redrawn)
    try:
        g = exact_draft(raw_logo, r + 2, c + 2)
        got = to_dmc(g, chart) if g else None
    except Exception:
        logger.exception("[needlepoint-ai] the exact draft failed")
        got = None
    if got:
        cells, palette = got
        cells = symmetrize(cells)
        options.append({"rows": len(cells), "cols": len(cells[0]), "cells": cells, "palette": palette, "label": "Exact shape"})
    for png in images:
        try:
            got = to_dmc(drop_background(read_chart(png, geo)), chart)
        except Exception:
            logger.exception("[needlepoint-ai] couldn't read a draft")
            got = None
        if got:
            cells, palette = got
            cells = symmetrize(cells)
            options.append({"rows": len(cells), "cols": len(cells[0]), "cells": cells, "palette": palette, "label": "Redrawn"})
    if not options:
        raise NeedlepointAIError("The drawings couldn't be read. Try again.")
    return {"product": product, "chart": {"rows": r, "cols": c}, "options": options}
