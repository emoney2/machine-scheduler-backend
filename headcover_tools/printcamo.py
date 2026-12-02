"""Printed camo (Duck / Light) onto a product: the same print at the same scale as every other product, each cut
piece filled from its own spot of the (mirror-tiled, seamless) print. python printcamo.py STUDIO_DATA duck|light BASE NEW"""
import json, os, sys, shutil
import numpy as np, scipy.ndimage as nd
from PIL import Image
OUT, NAME, BASE, NEW = sys.argv[1:5]
SRC = '/home/claude/stockcamo'
PAL = {'duck': [(212, 188, 148), (108, 116, 84), (115, 90, 58), (75, 72, 62)], 'light': [(255, 255, 255), (243, 243, 243), (231, 231, 231)]}
NAMES = {'duck': ['Tan', 'Green', 'Brown', 'Dark'], 'light': ['White', 'Light grey', 'Grey']}
STOCK = {'duck': ['#d4bc94', '#6c7454', '#735a3a', '#4b483e'], 'light': ['#ffffff', '#f3f3f3', '#e7e7e7']}
a = np.load(f'{SRC}/{NAME}_a.npy'); P = np.array(PAL[NAME], np.float32)
d = ((a[..., None, :] - P[None, None]) ** 2).sum(-1); lab = d.argmin(-1); far = d.min(-1) > 30 ** 2
if NAME == 'duck': far |= a.mean(-1) > 240
idx = nd.distance_transform_edt(far, return_distances=False, return_indices=True)
lab = nd.median_filter(lab[idx[0], idx[1]], size=5)
# clean the scan: specks and the striped weave left in a few spots become the colour around them
small = np.zeros(lab.shape, bool)
for j in range(len(PAL[NAME])):
    cc, n_ = nd.label(lab == j); sz = nd.sum(np.ones_like(cc), cc, range(1, n_ + 1))
    small |= np.isin(cc, 1 + np.where(sz < 900)[0])
idx = nd.distance_transform_edt(small, return_distances=False, return_indices=True)
lab = nd.median_filter(lab[idx[0], idx[1]], size=7)
def extend_h(A, B, O=560):
    """A then B side by side, overlapping O columns, joined along the path where the two prints agree most (image
    quilting), so the join follows the camo's own edges instead of a straight cut or a mirror."""
    W = A.shape[1]; a, b = A[:, W - O:], B[:, :O]
    # cheapest through the background colour both share, then any colour they share; a mismatch is costly
    cost = np.where(a != b, 1.0, np.where(a == 0, 0.0, 0.25)) + 0.002
    H = cost.shape[0]; acc = cost.copy(); back = np.zeros((H, O), int); S = 4   # the join can drift 4 px a row
    for y in range(1, H):
        prev = np.stack([np.r_[np.full(S - d if d < S else 0, np.inf) if d < S else [], acc[y - 1, max(0, d - S):O + min(0, d - S)], np.full(max(0, d - S), np.inf)] for d in range(2 * S + 1)])
        j = prev.argmin(0); back[y] = j - S; acc[y] += prev.min(0)
    cut = np.zeros(H, int); cut[-1] = acc[-1].argmin()
    for y in range(H - 1, 0, -1): cut[y - 1] = np.clip(cut[y] + back[y, cut[y]], 0, O - 1)
    out = np.empty((H, 2 * W - O), A.dtype); out[:, :W - O] = A[:, :W - O]; out[:, W:] = B[:, O:]
    cols = np.arange(O)[None, :]; out[:, W - O:W] = np.where(cols < cut[:, None], a, b)
    return out
def seam_cost(a, b, S=4):
    cost = np.where(a != b, 1.0, np.where(a == 0, 0.0, 0.25)) + 0.002
    H, O = cost.shape; acc = cost[0].copy()
    for y in range(1, H):
        prev = np.stack([np.r_[np.full(S - d, np.inf) if d < S else [], acc[max(0, d - S):O + min(0, d - S)], np.full(max(0, d - S), np.inf)] for d in range(2 * S + 1)])
        acc = cost[y] + prev.min(0)
    return acc.min() / H
def best_roll(A, O=560):
    """the vertical shift of the next copy whose cheapest join with A (along shared background) costs least"""
    a = A[::4, -O::4]; best = None
    for r in range(0, A.shape[0], 16):
        b = np.roll(A, r, 0)[::4, :O:4]
        c = seam_cost(a, b, 2)
        if best is None or c < best[0]: best = (c, r)
    return best[1]
big = lab
for _ in range(2): big = extend_h(big, np.roll(big, best_roll(big, 560), 0), 560)          # wider
big = extend_h(big.T, np.roll(big.T, best_roll(big.T, 560), 0), 560).T                     # taller
print('print area', big.shape)
td = lambda t: os.path.join(OUT, 'templates', t)
B = json.load(open(os.path.join(td(BASE), 'template.json'))); W, H = B['w'], B['h']
region = np.asarray(Image.open(os.path.join(td(BASE), B.get('frame', 'frame.png'))).convert('RGBA'))[..., 3] < 40
for key in ('fur', 'handles'):
    m = (B.get(key) or {}).get('mask')
    if m: region &= ~(np.asarray(Image.open(os.path.join(td(BASE), m)).convert('RGBA'))[..., 3] > 40)
region = nd.binary_dilation(region, iterations=2) & ~(np.asarray(Image.open(os.path.join(td(BASE), B.get('frame', 'frame.png'))).convert('RGBA'))[..., 3] > 250) | region
k = (1158 / 466) * 60 / B['pxPerInch']   # print px per template px: the same real size as the driver
ys, xs = np.mgrid[0:H, 0:W]; m = np.zeros((H, W), int)
comp, nc = nd.label(region)
for c in range(1, nc + 1):
    cm = comp == c; yy, xx = np.where(cm); oy, ox = yy.min(), xx.min()
    pw, ph = (xx.max() - ox + 1) * k, (yy.max() - oy + 1) * k
    # the original print, either way round, when the piece fits in it (no joins at all); else the stitched-out print
    src = next((L for L in (lab, lab.T) if L.shape[1] >= pw + 2 and L.shape[0] >= ph + 2), big)
    sx = (c * 311) % max(1, int(src.shape[1] - pw)); sy = (c * 523) % max(1, int(src.shape[0] - ph))   # each piece its own part
    m[cm] = src[((ys[cm] - oy) * k + sy).astype(int) % src.shape[0], ((xs[cm] - ox) * k + sx).astype(int) % src.shape[1]]
os.makedirs(td(NEW), exist_ok=True)
for f in os.listdir(td(NEW)):
    if f.startswith('slot-'): os.remove(os.path.join(td(NEW), f))
for f in os.listdir(td(BASE)):
    if f.endswith('.png') and not f.startswith('slot-'): shutil.copy(os.path.join(td(BASE), f), os.path.join(td(NEW), f))
slots = []
for j in range(len(PAL[NAME])):
    mm = (region & (m == j)).astype(np.uint8) * 255
    Image.fromarray(np.dstack([np.zeros_like(mm)] * 3 + [mm])).save(os.path.join(td(NEW), f'slot-{j}.png'), optimize=True)
    slots.append({'name': NAMES[NAME][j], 'mask': f'slot-{j}.png'})
old = json.load(open(os.path.join(td(NEW), 'template.json'))) if os.path.exists(os.path.join(td(NEW), 'template.json')) else {}
T = {k_: v for k_, v in B.items() if k_ not in ('slots', 'notes', 'markers', 'body', 'design', 'name', 'logoFrom')}
T.update({'name': f'{NAME.title()} Camo', 'design': 'stockcamo', 'printed': True, 'stock': STOCK[NAME], 'stockNames': NAMES[NAME], 'slots': slots,
          'logo': old.get('logo', B.get('logo')), 'notes': [f'{NAME.title()} Camo print, each piece its own part of the print (same scale as the driver)']})
json.dump(T, open(os.path.join(td(NEW), 'template.json'), 'w'), indent=1)
print(NEW, 'pieces', nc)
