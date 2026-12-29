"""Barrel Fairway: the Barrel's templates and 3D proof laid out on the fairway's own cut pattern.

There is no separate 3Draw for the fairway: it is the same cover, smaller. Its cut pattern is Galloway National's
(order 1122, CutFile.dxf): body 12.747" wide at the top, 11.955" at the bottom, 9.997" tall, round top 4.397".
Every "Barrel" template gets a "-fairway" twin with its art areas moved onto that pattern, and the 3D views read
from it, so the flats and print files come out at the fairway's true size.

    cd backend && python -m headcover_tools.barrel_fairway      (again after any change to the Barrel's own files)
"""
import json
import os
import shutil
import zlib

import numpy as np
from PIL import Image, ImageDraw

DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "studio_data")
PPI, W, H = 60, 1071, 1235          # working flat; the PSD canvas is 5x (300 ppi, 5356 x 6176)
# the Barrel (driver) flat, inches: centre of the top and its width, the body's centre line, top edge and size
D = {"cx": 2678 / 300, "cy": 1640 / 300, "top": 5.073, "bx": 2686 / 300, "by": 2573 / 300, "w": 15.0, "h": 11.487}
# the fairway's, on the same canvas (as in Design Templates/BarrelFairwayTemplate.psd)
F = {"cx": 2678 / 300, "cy": 1741 / 300, "top": 4.397, "bx": 2686 / 300, "by": 2573 / 300, "w0": 12.747, "w1": 11.955, "h": 9.997}
SPLIT = 2487 / 300                  # driver flat: above this line is the top, below it the body
F_SPLIT = 2487 / 300                # the gap between the two pieces is in the same place on the fairway
KT, KB, KH = F["top"] / D["top"], F["w0"] / D["w"], F["h"] / D["h"]
# cut lines, inches from the body's top centre / the top's centre
BODY = [(-6.373, 0), (-3.172, 0), (-3.092, .077), (-3.012, 0), (-.08, 0), (0, .077), (.08, 0), (3.012, 0), (3.093, .077),
        (3.173, 0), (6.374, 0), (5.979, 9.997), (-5.974, 9.997)]
LINE = (47, 63, 65, 255)


def half(t):
    return (F["w0"] + (F["w1"] - F["w0"]) * t) / 2


def to_fairway(x, y):
    """A point on the driver flat (inches) -> the same spot on the fairway flat."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    t = (y - D["by"]) / D["h"]
    bx, by = F["bx"] + (x - D["bx"]) / (D["w"] / 2) * half(t), F["by"] + t * F["h"]
    tx, ty = F["cx"] + (x - D["cx"]) * KT, F["cy"] + (y - D["cy"]) * KT
    top = y < SPLIT
    return np.where(top, tx, bx), np.where(top, ty, by)


def to_driver(x, y):
    t = (y - F["by"]) / F["h"]
    bx, by = D["bx"] + (x - F["bx"]) / half(t) * (D["w"] / 2), D["by"] + t * D["h"]
    tx, ty = D["cx"] + (x - F["cx"]) / KT, D["cy"] + (y - F["cy"]) / KT
    top = y < F_SPLIT
    return np.where(top, tx, bx), np.where(top, ty, by)


def warp(path):
    a = np.array(Image.open(path).convert("RGBA")).astype(float)
    a[..., :3] *= a[..., 3:4] / 255
    yy, xx = np.mgrid[0:H, 0:W]
    sx, sy = to_driver((xx + .5) / PPI, (yy + .5) / PPI)
    sx, sy = np.clip(sx * PPI - .5, 0, W - 1.001), np.clip(sy * PPI - .5, 0, H - 1.001)
    ix, iy = sx.astype(int), sy.astype(int)
    fx, fy = (sx - ix)[..., None], (sy - iy)[..., None]
    o = (a[iy, ix] * (1 - fx) + a[iy, ix + 1] * fx) * (1 - fy) + (a[iy + 1, ix] * (1 - fx) + a[iy + 1, ix + 1] * fx) * fy
    al = np.maximum(o[..., 3:4], 1e-6)
    o[..., :3] = np.where(o[..., 3:4] > 0, o[..., :3] * 255 / al, 0)
    return Image.fromarray(np.clip(np.round(o), 0, 255).astype(np.uint8), "RGBA")


def word(proof, box, height=None, rgb=None):
    """A title word lifted from another product's proof page, so the lettering matches."""
    im = Image.open(os.path.join(DATA, "proofs", proof, "overlay.png")).convert("RGBA").crop(box)
    im = im.crop(im.getchannel("A").point(lambda v: 255 if v > 40 else 0).getbbox())
    if height and height != im.height:
        im = im.resize((round(im.width * height / im.height), height), Image.LANCZOS)
    if rgb:
        c = Image.new("RGBA", im.size, tuple(rgb) + (255,))
        c.putalpha(im.getchannel("A"))
        im = c
    return im


def frame():
    s = 4
    big = Image.new("L", (W * s, H * s), 255)
    line = Image.new("L", (W * s, H * s), 0)
    body = [((F["bx"] + x) * PPI * s, (F["by"] + y) * PPI * s) for x, y in BODY]
    r, n = F["top"] / 2, 0.088
    circ = []
    for q in range(4):                 # the round top, with a notch at each quarter
        a0 = q * np.pi / 2
        for a in np.linspace(a0 + n / r, a0 + np.pi / 2 - n / r, 60):
            circ.append((r * np.cos(a), r * np.sin(a)))
        a1 = a0 + np.pi / 2
        circ.append(((r - .09) * np.cos(a1), (r - .09) * np.sin(a1)))
    circ = [((F["cx"] + x) * PPI * s, (F["cy"] + y) * PPI * s) for x, y in circ]
    for poly in (body, circ):
        ImageDraw.Draw(big).polygon(poly, fill=0)
        ImageDraw.Draw(line).line(poly + poly[:2], fill=255, width=5, joint="curve")
    sheet, line = (im.resize((W, H), Image.BOX) for im in (big, line))
    out = Image.new("RGBA", (W, H), (255, 255, 255, 0))
    out.putalpha(sheet)
    ink = Image.new("RGBA", (W, H), LINE)
    ink.putalpha(line)
    out.alpha_composite(ink)
    g = (168, 184, 182)
    cx = 881                            # where BARREL / DRIVER sit on the Barrel's flat
    for w, y in ((word("barrel", (40, 30, 250, 110), 34, g), 80), (word("fairway", (0, 20, 250, 90), 34, g), 139)):
        out.alpha_composite(w, (cx - w.width // 2, y))
    return out


def fur(src):
    """The fur edge under the body, cut to the fairway's width."""
    im = Image.open(src).convert("RGBA")
    y0 = im.getbbox()[1]
    edge = (D["by"] + D["h"]) * PPI
    w = round(F["w1"] * PPI) + 8
    strip = im.crop((81, y0, 81 + 906, H))
    x0 = round((F["bx"] - F["w1"] / 2) * PPI) - 5
    out = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    y = round((F["by"] + F["h"]) * PPI - (edge - y0))
    out.paste(strip.crop((0, 0, w // 2, strip.height)), (x0, y))
    out.paste(strip.crop((906 - (w - w // 2), 0, 906, strip.height)), (x0 + w // 2, y))
    a = np.array(out)                  # nothing above the body's bottom edge between its corners
    a[: round((F["by"] + F["h"]) * PPI), x0 + 5: x0 + w - 4, 3] = 0
    return Image.fromarray(a, "RGBA")


def rect(r):
    """A box on the round top (logo, plate...), the same share of the smaller top."""
    x, y = to_fairway((r["x"] + r["w"] / 2) / PPI, (r["y"] + r["h"] / 2) / PPI)
    w, h = r["w"] * KT, r["h"] * KT
    return {**r, "x": round(float(x) * PPI - w / 2, 2), "y": round(float(y) * PPI - h / 2, 2), "w": round(w, 2), "h": round(h, 2)}


def pt(x, y):
    a, b = to_fairway(x / PPI, y / PPI)
    return round(float(a) * PPI, 1), round(float(b) * PPI, 1)


def template(src, dst):
    T = json.load(open(os.path.join(src, "template.json"), encoding="utf-8"))
    os.makedirs(dst, exist_ok=True)
    T["product"] = "Barrel Fairway"
    if T.get("logoFrom"):
        T["logoFrom"] += "-fairway"
    if T.get("logo"):
        T["logo"] = rect(T["logo"])
    if T.get("logos"):
        T["logos"] = [rect(r) for r in T["logos"]]
    if T.get("patch"):
        P = T["patch"]
        P["cx"], P["cy"] = pt(P["cx"], P["cy"])
        P["r"] = round(P["r"] * KT, 1)
    if T.get("stripes"):
        S = T["stripes"]
        S["cx"], S["cy"] = pt(S["cx"], S["cy"])
        S["widths"] = [round(w * KB, 1) for w in S["widths"]]
    if T.get("camotext"):
        C = T["camotext"]
        x0, y0 = pt(C["camo"][0], C["camo"][1])
        C["cx"], C["cy"] = pt(C["cx"], C["cy"])
        C["len"], C["thick"] = round(C["len"] * KH), round(C["thick"] * KB)
        C["camo"] = [x0, y0, round(C["camo"][2] * KB, 1), round(C["camo"][3] * KH, 1)]
    for f in sorted(os.listdir(src)):
        if f.endswith(".png") and f not in ("frame.png", "fur.png"):
            warp(os.path.join(src, f)).save(os.path.join(dst, f), optimize=True)
    frame().save(os.path.join(dst, "frame.png"), optimize=True)
    fur(os.path.join(src, "fur.png")).save(os.path.join(dst, "fur.png"), optimize=True)
    if T.get("oldSchool"):              # spots given as shares of the pattern's own box
        def box(p):
            a = np.array(Image.open(p).convert("RGBA"))[..., 3] > 128
            ys, xs = np.where(a)
            return xs.min(), ys.min(), xs.max() + 1 - xs.min(), ys.max() + 1 - ys.min()
        A, B = box(os.path.join(src, T["pattern"]["front"])), box(os.path.join(dst, T["pattern"]["front"]))

        def share(fx, fy):
            x, y = pt(A[0] + fx * A[2], A[1] + fy * A[3])
            return round((x - B[0]) / B[2], 4), round((y - B[1]) / B[3], 4)
        O = T["oldSchool"]
        O["num"] = [*share(*O["num"][:2]), *share(*O["num"][2:])]
        O["band"]["fx"], O["band"]["fy"] = share(O["band"]["fx"], O["band"]["fy"])
        L = O["logo"]
        L["fx"], L["fy"] = share(L["fx"], L["fy"])
        L["w"], L["maxW"] = round(L["w"] * KB, 2), round(L["maxW"] * KB, 2)
    T["notes"] = ["made from the Barrel's template by headcover_tools/barrel_fairway.py"]
    json.dump(T, open(os.path.join(dst, "template.json"), "w", encoding="utf-8"), indent=1)


def titled(second, box):
    """The Barrel's page with BARREL DRIVER / BARREL FAIRWAY in the corner."""
    ov = Image.open(os.path.join(DATA, "proofs", "barrel", "overlay.png")).convert("RGBA")
    ov.paste((0, 0, 0, 0), (250, 30, 520, 110))
    ov.alpha_composite(word(second, box, 35), (258, 50))
    return ov


def proof():
    src, dst = (os.path.join(DATA, "proofs", d) for d in ("barrel", "barrel-fairway"))
    os.makedirs(dst, exist_ok=True)
    P = json.load(open(os.path.join(src, "proof.json"), encoding="utf-8"))
    P["name"] = "Barrel Fairway"
    for v in P["views"]:
        x, y, w, h = v["bbox"]
        d = np.frombuffer(zlib.decompress(open(os.path.join(src, v["uv"]), "rb").read()), np.int16).reshape(h, w, 2)
        uv = np.cumsum(d.astype(np.int64), 1) & 0xFFFF
        none = uv[..., 0] == 65535
        fx, fy = to_fairway(uv[..., 0] / 300, uv[..., 1] / 300)
        u = np.where(none, 65535, np.clip(np.round(fx * 300), 0, P["contentW"] - 1)).astype(np.int64)
        t = np.where(none, 65535, np.clip(np.round(fy * 300), 0, P["contentH"] - 1)).astype(np.int64)
        o = np.stack([u, t], -1)
        dd = o.copy()
        dd[:, 1:] = o[:, 1:] - o[:, :-1]
        open(os.path.join(dst, v["uv"]), "wb").write(zlib.compress(dd.astype(np.uint16).tobytes(), 9))
        shutil.copyfile(os.path.join(src, v["base"]), os.path.join(dst, v["base"]))
    shutil.copyfile(os.path.join(src, P["fur"]["png"]), os.path.join(dst, P["fur"]["png"]))
    fair, drv = titled("fairway", (0, 20, 250, 90)), titled("driver", (0, 20, 250, 90))
    fair.save(os.path.join(dst, "overlay.png"), optimize=True)
    drv.save(os.path.join(src, "overlay.png"), optimize=True)
    json.dump(P, open(os.path.join(dst, "proof.json"), "w", encoding="utf-8"), indent=1)


def main():
    path = os.path.join(DATA, "catalog.json")
    cat = json.load(open(path, encoding="utf-8"))
    for e in [e for e in cat["templates"] if e["id"] == "barrel" or e["id"].endswith("-barrel")]:
        nid = e["id"] + "-fairway"
        template(os.path.join(DATA, e["dir"]), os.path.join(DATA, "templates", nid))
        if not any(x["id"] == nid for x in cat["templates"]):
            cat["templates"].insert(cat["templates"].index(e) + 1, {"id": nid, "dir": f"templates/{nid}/"})   # next to the Barrel in the Studio's lists
        print(nid)
    proof()
    if not any(x["id"] == "barrel-fairway" for x in cat["proofs"]):
        cat["proofs"].append({"id": "barrel-fairway", "dir": "proofs/barrel-fairway/"})
    json.dump(cat, open(path, "w", encoding="utf-8", newline="\n"), indent=2)


if __name__ == "__main__":
    main()
