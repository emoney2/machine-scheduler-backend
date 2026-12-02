"""The range finder PSD's canvas cut off the gusset (top and bottom) and the flap's right edge. Pad every range finder
template (190 px top and bottom, 10 px right, at 60 ppi), run the gusset its full 15.75 in (the panels' sides and
bottom), shift every placement, and move the 3D proof's map to match. python rf_extend.py STUDIO_DATA"""
import json, os, sys, zlib, glob
import numpy as np
from PIL import Image
OUT = sys.argv[1]
P, R = 190, 10                       # padding (template px): top and bottom, right
OLD_W, OLD_H = 920, 591
W, H = OLD_W + R, OLD_H + 2 * P
NOTCH, HALF = 295, 473               # the gusset's centre mark; half its length
G0, G1 = NOTCH - HALF + P, NOTCH + HALF + P   # gusset ends, new rows
GX0, GX1 = 600, 680                  # the gusset's columns (cut lines included)
SRC0, Q = 320, 200                   # a stretch of gusset with no notch, repeated to lengthen it
def src_row(t_old):                  # old row to copy for an old-coordinate row outside the old canvas
    return SRC0 + (t_old - SRC0) % Q
def extend(a, fill):
    """a: old image array (H,W[,C]). Pad, then lengthen the gusset by repeating its middle."""
    shape = (H, W) + a.shape[2:]
    out = np.empty(shape, a.dtype); out[...] = fill
    out[P:P + OLD_H, :OLD_W] = a
    for y in list(range(G0, P)) + list(range(P + OLD_H, G1 + 1)):
        out[y, GX0:GX1] = a[src_row(y - P), GX0:GX1]
    return out
tdirs = sorted(glob.glob(os.path.join(OUT, 'templates', '*range*case*')))
for d in tdirs:
    T = json.load(open(os.path.join(d, 'template.json')))
    if T.get('h') != OLD_H: print('skip (done?)', d); continue
    for f in os.listdir(d):
        if not f.endswith('.png'): continue
        im = Image.open(os.path.join(d, f)); mode = im.mode
        a = np.asarray(im)
        if f == 'frame.png':
            a = np.asarray(im.convert('RGBA'))
            o = extend(a, np.array([255, 255, 255, 255], np.uint8))
            for y in (G0, G1):   # cut line across each end
                row = o[y, GX0:GX1]; inside = row[:, 3] < 40; row[inside] = (90, 90, 90, 255)
            o[:G0, GX0:GX1] = (255, 255, 255, 255); o[G1 + 1:, GX0:GX1] = (255, 255, 255, 255)
            Image.fromarray(o, 'RGBA').save(os.path.join(d, f))
        else:
            fill = np.zeros(a.shape[2:], a.dtype) if a.ndim == 3 else (255 if f == 'quilt-shade.png' and a.mean() > 128 else 0)
            o = extend(a, fill)
            if f.startswith('quilt-shade'):   # flat shading outside the pieces
                pass
            Image.fromarray(o, mode).save(os.path.join(d, f))
    T['w'], T['h'] = W, H
    def sy(o, *keys):
        for k in keys:
            if o and k in o and o[k] is not None: o[k] = round(o[k] + P, 2)
    sy(T.get('logo'), 'y')
    for L in T.get('logos') or []: sy(L, 'y')
    sy(T.get('stripes'), 'cy'); sy(T.get('patch'), 'cy')
    if T.get('camotext'):
        sy(T['camotext'], 'cy')
        if T['camotext'].get('camo'): T['camotext']['camo'][1] += P
    if T.get('oldSchool'): print('note: oldSchool fractions follow the front box', d)
    T.setdefault('notes', []).append('canvas padded so the gusset runs its full length (15.75 in)')
    json.dump(T, open(os.path.join(d, 'template.json'), 'w'), indent=1)
    print('done', os.path.basename(d))
# the 3D proof: the same pieces, now further down the page
pd = os.path.join(OUT, 'proofs', 'range-finder-case'); PJ = json.load(open(os.path.join(pd, 'proof.json')))
k = PJ['contentW'] / OLD_W
if PJ['contentH'] < 800:
    dv = round(P * k)
    for v in PJ['views']:
        x0, y0, w, h = v['bbox']; p = os.path.join(pd, v['uv'])
        d = np.frombuffer(zlib.decompress(open(p, 'rb').read()), np.int16).astype(np.int32).reshape(h, w, 2) & 0xffff
        U = np.cumsum(d[..., 0], 1) & 0xffff; V = np.cumsum(d[..., 1], 1) & 0xffff   # undo the row deltas
        none = (U == 65535) | (V == 65535)
        V = np.where(none, V, V + dv)
        inter = np.stack([np.where(none, 65535, U), np.where(none, 65535, V)], -1)
        dd = inter.copy(); dd[:, 1:] = inter[:, 1:] - inter[:, :-1]
        open(p, 'wb').write(zlib.compress(dd.astype(np.int16).tobytes(), 9))
    PJ['contentW'] = round(W * k); PJ['contentH'] = round(H * k)
    json.dump(PJ, open(os.path.join(pd, 'proof.json'), 'w'), indent=1)
    print('proof moved down', dv, 'content', PJ['contentW'], PJ['contentH'])
