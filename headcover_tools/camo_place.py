"""House camo onto another product, piece by piece, with no tiling: each cut piece takes its own whole area of
the driver's camo (same shapes, same 60 ppi scale), so every product reads as the same camo, just placed differently.
python camo_place.py STUDIO_DATA SRC_TEMPLATE BASE_TEMPLATE NEW_ID 'cx,cy;cx,cy;...'  (preferred source centres, per piece by area, biggest first)"""
import json, os, sys, shutil
import numpy as np
from PIL import Image
from scipy import ndimage
OUT, SRC, BASE, NEW, PREF = sys.argv[1:6]
T = lambda t: json.load(open(os.path.join(OUT, 'templates', t, 'template.json')))
S, B = T(SRC), T(BASE)
sd, bd, nd = (os.path.join(OUT, 'templates', x) for x in (SRC, BASE, NEW))
masks = [np.asarray(Image.open(os.path.join(sd, s['mask'])).convert('RGBA'))[..., 3] for s in S['slots']]
# the source's camo panel: its cut piece that the camo shapes sit on (spaces between shapes are the base leather)
sfr = np.asarray(Image.open(os.path.join(sd, S.get('frame', 'frame.png'))).convert('RGBA'))[..., 3] < 40
slab, _ = ndimage.label(sfr)
ids, cnt = np.unique(slab[(np.max(masks, 0) > 128) & (slab > 0)], return_counts=True)
inside_src = ndimage.binary_erosion(slab == ids[cnt.argmax()], iterations=6)
SCALE = float(os.environ.get('SCALE', '1'))   # bigger camo shapes on small products (the range finder's own camo is ~2x)
if SCALE != 1:
    masks = [np.clip(ndimage.zoom(m.astype(np.float32), SCALE, order=1), 0, 255).astype(np.uint8) for m in masks]
    inside_src = ndimage.zoom(inside_src.astype(np.uint8), SCALE, order=0) > 0
fr = np.asarray(Image.open(os.path.join(bd, B.get('frame', 'frame.png'))).convert('RGBA'))[..., 3] < 40
lab, n = ndimage.label(fr)
pieces = sorted([lab == i for i in range(1, n + 1) if (lab == i).sum() > 300], key=lambda m: -m.sum())
prefs = [tuple(map(float, p.split(','))) for p in PREF.split(';')]
H, W = B['h'], B['w']
outs = [np.zeros((H, W), np.uint8) for _ in masks]
# a piece longer than the source panel (the range finder's gusset) is cut at its middle into two
split = []
for pm in pieces:
    ys, xs = np.where(pm)
    if ys.max() - ys.min() + 8 > inside_src.shape[0] * 0.9 and (ys.max() - ys.min()) > (xs.max() - xs.min()) * 4:
        mid = (ys.min() + ys.max()) // 2; a = pm.copy(); a[mid:] = False; b = pm.copy(); b[:mid] = False; split += [a, b]
    else:
        split.append(pm)
pieces = split
for k, pm in enumerate(pieces):
    pm = ndimage.binary_dilation(pm, iterations=3)
    ys, xs = np.where(pm); y0, x0 = ys.min(), xs.min(); ph, pw = ys.max() - y0 + 1, xs.max() - x0 + 1
    crop = pm[y0:y0 + ph, x0:x0 + pw]
    if str(k) in os.environ.get('SOLID', '').split(','):   # e.g. the gusset: plain leather, no camo
        print('piece', k, (pw, ph), 'solid'); continue
    busy = str(k) in os.environ.get('BUSY', '').split(',')   # e.g. the flap: the spot showing the most camo pieces
    want = prefs[k % len(prefs)]; best = None
    for sy in range(0, inside_src.shape[0] - ph, 6):
        for sx in range(0, inside_src.shape[1] - pw, 6):
            if inside_src[sy:sy + ph, sx:sx + pw][crop].all():
                if busy:
                    n = 0
                    for m in masks:
                        sub = (m[sy:sy + ph, sx:sx + pw] > 128) & crop
                        lab_, nn = ndimage.label(sub); sz = ndimage.sum(sub, lab_, range(1, nn + 1)) if nn else []
                        n += int((np.asarray(sz) > crop.sum() * 0.02).sum())
                    d = -n + ((sx + pw / 2 - want[0]) ** 2 + (sy + ph / 2 - want[1]) ** 2) * 1e-7
                else:
                    d = (sx + pw / 2 - want[0]) ** 2 + (sy + ph / 2 - want[1]) ** 2
                if best is None or d < best[0]: best = (d, sx, sy)
    if best is None: raise SystemExit(f'piece {k} ({pw}x{ph}) does not fit in the source camo')
    _, sx, sy = best; print('piece', k, (pw, ph), '<- source', (sx, sy))
    for o, m in zip(outs, masks):
        o[y0:y0 + ph, x0:x0 + pw][crop] = m[sy:sy + ph, sx:sx + pw][crop]
os.makedirs(nd, exist_ok=True)
for f in os.listdir(bd):
    if f.endswith('.png') and not f.startswith('slot-'): shutil.copy(os.path.join(bd, f), os.path.join(nd, f))
slots = []
for i, (o, s) in enumerate(zip(outs, S['slots'])):
    im = np.zeros((H, W, 4), np.uint8); im[..., 3] = o; Image.fromarray(im).save(os.path.join(nd, f'slot-{i}.png'))
    slots.append({'name': s['name'], 'mask': f'slot-{i}.png'})
N = {**{k: v for k, v in B.items() if k not in ('design', 'name', 'notes')}, 'name': 'Camo', 'slots': slots,
     'body': S.get('body') or B.get('body'), 'notes': [f'house camo from {SRC}, each piece its own area of it (no tiling)']}
json.dump(N, open(os.path.join(nd, 'template.json'), 'w'), indent=1)
