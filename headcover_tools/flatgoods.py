"""Exotic templates for the Scorecard Holder and Yardage Book Holder from their PSDs (300 dpi -> 60 ppi).
Flat only (no 3D proof): the outside is the leather; pockets, stitching and the fold are drawn over it.
python flatgoods.py STUDIO_DATA PSD_DIR"""
import json, os, sys
import numpy as np
from PIL import Image
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from headcover_tools import psdread
OUT, SRC = sys.argv[1:3]
K = 0.2
def load(f):
    W, H, L = psdread.parse(os.path.join(SRC, f)); return W, H, {l['name']: l for l in L}
def layer(W, H, l, alpha_only=False):
    t, lf, b, r = l['rect']; d = l['data']
    a = np.dstack([d[0], d[1], d[2], d.get(-1, np.full_like(d[0], 255))]).astype(np.uint8)
    im = Image.new('RGBA', (W, H), (0, 0, 0, 0)); im.alpha_composite(Image.fromarray(a), (max(lf, 0), max(t, 0))); return im
def small(im, W, H): return im.resize((round(W * K), round(H * K)), Image.LANCZOS)
def fade(im, k):
    a = np.asarray(im).copy(); a[..., 3] = (a[..., 3] * k).astype(np.uint8); return Image.fromarray(a)
def save(tid, product, frame, logo, note):
    d = os.path.join(OUT, 'templates', tid); os.makedirs(d, exist_ok=True)
    frame.save(os.path.join(d, 'frame.png'))
    T = {'name': 'Exotic', 'product': product, 'w': frame.width, 'h': frame.height, 'pxPerInch': 60, 'design': 'exotic', 'slots': [],
         'frame': 'frame.png', 'logo': logo, 'notes': [note]}
    json.dump(T, open(os.path.join(d, 'template.json'), 'w'), indent=1)
    cat = os.path.join(OUT, 'catalog.json'); c = json.load(open(cat))
    if tid not in [e['id'] for e in c['templates']]: c['templates'].append({'id': tid, 'dir': f'templates/{tid}/'})
    json.dump(c, open(cat, 'w'), indent=2)
def logo_at(cx, cy, s): return {'x': round(cx * K - s / 2, 2), 'y': round(cy * K - s / 2, 2), 'w': s, 'h': s, 'rot': 0}

# Scorecard holder: outside (bottom piece) and the inside's corner leather are the leather; pockets, stitching on top
W, H, L = load('ScorecardHolder.psd')
# the leather: the outside and the inside's corner pockets (red in the PSD); the inside lining is black
pk = np.asarray(layer(W, H, L['Pockets'])).copy()
red = (pk[..., 3] > 128) & (pk[..., 0] > 120) & (pk[..., 1] < 60) & (pk[..., 2] < 60)
leather = np.maximum(np.asarray(layer(W, H, L['Outside']))[..., 3], red * 255)
pk[red] = 0
over = Image.new('RGBA', (W, H), (0, 0, 0, 0))
lin = np.asarray(layer(W, H, L['Inside'])).copy(); lin[..., :3] = 22; lin[red] = 0
over.alpha_composite(Image.fromarray(lin)); over.alpha_composite(Image.fromarray(pk))
st = np.asarray(layer(W, H, L['Stitch'])).copy(); st[(lin[..., 3] > 128) & (st[..., 3] > 0), :3] = 120   # grey thread on the black lining
over.alpha_composite(Image.fromarray(st))
j = np.asarray(layer(W, H, L['Layer 1'])).copy(); j[..., :3] = 70; over.alpha_composite(Image.fromarray(j))   # JR stamp, debossed
over.alpha_composite(fade(layer(W, H, L['Ellipse 1 copy']), 0.35))   # the fold
bg = np.zeros((H, W, 4), np.uint8); bg[leather < 128] = (255, 255, 255, 255)
fr = Image.fromarray(bg); fr.alpha_composite(over)
t, lf, b, r = L['Outside']['rect']
save('exotic-scorecard-holder', 'Scorecard Holder', small(fr, W, H), logo_at((lf + r) / 2 + (r - lf) / 4, (t + b) / 2, 70),
     'outside in the leather (logo on the front cover), inside pockets as drawn; from ScorecardHolder.psd')

# Yardage book holder: outside is the leather; the inside is black, pockets and stitching shown in grey
W, H, L = load('Yardagebook Holder Template.psd')
out = np.asarray(layer(W, H, L['Main Material']))[..., 3]
bg = np.zeros((H, W, 4), np.uint8); bg[out < 128] = (255, 255, 255, 255)
fr = Image.fromarray(bg)
lab = np.asarray(layer(W, H, L['INSIDE'])).copy()   # the sheet's labels: keep the dark text only
dark = (lab[..., 3] > 0) & (lab[..., :3].mean(-1) < 200); lab[~dark] = 0; lab[(out >= 128)] = 0
fr.alpha_composite(Image.fromarray(lab))
ins = Image.new('RGBA', (W, H), (0, 0, 0, 0))
for n in ['Inside', 'Pockets', 'Rectangle 1']: ins.alpha_composite(layer(W, H, L[n]))
a = np.asarray(ins).astype(float); g = a[..., :3].mean(-1, keepdims=True)
blk = np.concatenate([np.clip(18 + (g - g[a[..., 3] > 0].min()) * 0.25, 18, 60)] * 3 + [a[..., 3:4]], -1).astype(np.uint8)   # black leather, pocket edges a shade lighter
fr.alpha_composite(Image.fromarray(blk))
st = np.asarray(layer(W, H, L['Inside Stitching'])).copy(); ia = np.asarray(ins)[..., 3] > 128
st[ia, :3] = 120   # stitching on the black inside: grey thread
fr.alpha_composite(Image.fromarray(st)); fr.alpha_composite(layer(W, H, L['TopStitch']))
st1 = np.asarray(layer(W, H, L['Layer 1'])).copy(); st1[..., :3] = 70; fr.alpha_composite(Image.fromarray(st1))   # JR stamp, debossed
fr.alpha_composite(fade(layer(W, H, L['Shadows']), 0.35))
t, lf, b, r = L['Main Material']['rect']; fold = (L['Shadows']['rect'][0] + L['Shadows']['rect'][2]) / 2
save('exotic-yardage-book-holder', 'Yardage Book Holder', small(fr, W, H), logo_at((lf + r) / 2, (fold + b) / 2, 80),
     'outside in the leather (logo on the front cover), black inside; from Yardagebook Holder Template.psd')
