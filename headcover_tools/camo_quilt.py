"""Grow a printed camo into one cohesive sheet from the original print (Efros-Freeman image quilting): the sheet is
built from many small pieces of the original, each chosen to match its neighbours, joined along the shapes' edges.
python camo_quilt.py duck|light OUT.npy [H W]"""
import sys, numpy as np, scipy.ndimage as nd
NAME, OUT = sys.argv[1:3]; OH, OW = (int(sys.argv[3]), int(sys.argv[4])) if len(sys.argv) > 4 else (3400, 3400)
SRC = '/home/claude/stockcamo'
PAL = {'duck': [(212, 188, 148), (108, 116, 84), (115, 90, 58), (75, 72, 62)], 'light': [(255, 255, 255), (243, 243, 243), (231, 231, 231)]}
a = np.load(f'{SRC}/{NAME}_a.npy'); P = np.array(PAL[NAME], np.float32)
d = ((a[..., None, :] - P[None, None]) ** 2).sum(-1); lab = d.argmin(-1); far = d.min(-1) > 30 ** 2
if NAME == 'duck': far |= a.mean(-1) > 240
idx = nd.distance_transform_edt(far, return_distances=False, return_indices=True)
lab = nd.median_filter(lab[idx[0], idx[1]], size=5)
small = np.zeros(lab.shape, bool)
for j in range(len(PAL[NAME])):
    cc, n_ = nd.label(lab == j); sz = nd.sum(np.ones_like(cc), cc, range(1, n_ + 1))
    small |= np.isin(cc, 1 + np.where(sz < 900)[0])
idx = nd.distance_transform_edt(small, return_distances=False, return_indices=True)
lab = nd.median_filter(lab[idx[0], idx[1]], size=7).astype(np.int8)
lab = lab[20:-20, 20:-20]   # the scan's edges
import os
valid = np.ones(lab.shape, bool)
if os.environ.get('SRC_LAB'):   # a print read from an order file: its own label map and where the print is clean
    lab = np.load(os.environ['SRC_LAB']).astype(np.int8); valid = np.load(os.environ['SRC_VALID'])
orient = lambda x: [x, x[:, ::-1], x[::-1], x[::-1, ::-1], x.T, x.T[::-1], x.T[:, ::-1], x.T[::-1, ::-1]]   # camo reads the same any way round
srcs = list(zip(orient(lab), orient(valid)))
B, OV = int(os.environ.get('B', 360)), int(os.environ.get('OV', 110)); STEP = B - OV
rng = np.random.default_rng(7)
out = np.full((OH + B, OW + B), -1, np.int8)
def cut_cost(x, y): return np.where(x != y, 1.0, np.where(x == 0, 0.0, 0.2)) + 0.001
def min_cut(cost):   # cost: rows x OV, returns per row the column where the new block starts
    H, O = cost.shape; acc = cost.copy(); back = np.zeros((H, O), int)
    for r in range(1, H):
        p = np.stack([np.r_[np.inf, acc[r - 1, :-1]], acc[r - 1], np.r_[acc[r - 1, 1:], np.inf]])
        k = p.argmin(0); back[r] = k - 1; acc[r] += p.min(0)
    c = np.zeros(H, int); c[-1] = acc[-1].argmin()
    for r in range(H - 1, 0, -1): c[r - 1] = np.clip(c[r] + back[r, c[r]], 0, O - 1)
    return c
NC = len(PAL[NAME]); target = np.bincount(lab[valid].ravel(), minlength=NC) / valid.sum(); hist = np.zeros(NC)
for y in range(0, OH, STEP):
    for x in range(0, OW, STEP):
        tgt = out[y:y + B, x:x + B]; known = tgt >= 0
        best = []
        tries = 0
        while len(best) < 700 and tries < 40000:
            tries += 1
            s, sv = srcs[rng.integers(len(srcs))]
            sy, sx = rng.integers(0, s.shape[0] - B), rng.integers(0, s.shape[1] - B)
            if not sv[sy:sy + B:12, sx:sx + B:12].all(): continue   # only clean print
            blk = s[sy:sy + B, sx:sx + B]
            err = ((blk[::3, ::3] != tgt[::3, ::3]) & known[::3, ::3]).mean() if known.any() else 0
            hb = np.bincount(blk[::6, ::6].ravel(), minlength=NC).astype(float)
            mix = (hist + hb) / max(1, (hist + hb).sum())
            best.append((err + 1.5 * np.abs(mix - target).sum(), blk))   # keep the colours in the print's proportions
        best.sort(key=lambda t: t[0]); tol = best[0][0] * 1.08 + 1e-3
        pool = [b for e, b in best if e <= tol][:8]; blk = pool[rng.integers(len(pool))].copy()
        hist += np.bincount(blk[::6, ::6].ravel(), minlength=NC)
        mask = np.ones((B, B), bool)
        if x > 0:   # join on the left along the cheapest path
            c = min_cut(cut_cost(tgt[:, :OV], blk[:, :OV]))
            mask[:, :OV] &= np.arange(OV)[None, :] >= c[:, None]
        if y > 0:   # and on the top
            c = min_cut(cut_cost(tgt[:OV, :].T, blk[:OV, :].T))
            mask[:OV, :] &= (np.arange(OV)[:, None] >= c[None, :])
        mask |= ~known
        tgt[mask] = blk[mask]
    print('row', y, flush=True)
big = out[:OH, :OW]
# tidy the joins: a sliver left where two pieces met becomes the colour around it
small = np.zeros(big.shape, bool)
for j in range(len(PAL[NAME])):
    cc, n_ = nd.label(big == j); sz = nd.sum(np.ones_like(cc), cc, range(1, n_ + 1))
    small |= np.isin(cc, 1 + np.where(sz < 500)[0])
idx = nd.distance_transform_edt(small, return_distances=False, return_indices=True)
big = big[idx[0], idx[1]]
# round off the edges where pieces met: each colour's shape softened, the strongest wins
soft = np.stack([nd.gaussian_filter((big == j).astype(np.float32), 5) for j in range(len(PAL[NAME]))])
big = soft.argmax(0)
if NAME == 'duck':   # as in the original print, two shapes never touch: a thin line of the tan always runs between
    gap = 7
    dist = [nd.distance_transform_edt(big != j) for j in range(len(PAL[NAME]))]
    for j in range(1, len(PAL[NAME])):
        near_other = np.min([dist[i] for i in range(1, len(PAL[NAME])) if i != j], axis=0) < gap
        big[(big == j) & near_other] = 0
    soft = np.stack([nd.gaussian_filter((big == j).astype(np.float32), 2) for j in range(len(PAL[NAME]))]); big = soft.argmax(0)
np.save(OUT, big.astype(np.int8)); print('saved', big.shape)
