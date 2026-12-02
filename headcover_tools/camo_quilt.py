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
srcs = [lab, lab[:, ::-1], lab[::-1], lab[::-1, ::-1], lab.T, lab.T[::-1], lab.T[:, ::-1], lab.T[::-1, ::-1]]   # camo reads the same any way round
B, OV = 360, 110; STEP = B - OV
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
for y in range(0, OH, STEP):
    for x in range(0, OW, STEP):
        tgt = out[y:y + B, x:x + B]; known = tgt >= 0
        best = []
        for _ in range(1500):
            s = srcs[rng.integers(len(srcs))]
            sy, sx = rng.integers(0, s.shape[0] - B), rng.integers(0, s.shape[1] - B)
            blk = s[sy:sy + B, sx:sx + B]
            err = ((blk[::3, ::3] != tgt[::3, ::3]) & known[::3, ::3]).sum() if known.any() else 0
            best.append((err, blk))
        best.sort(key=lambda t: t[0]); tol = best[0][0] * 1.1 + 1
        pool = [b for e, b in best if e <= tol][:8]; blk = pool[rng.integers(len(pool))].copy()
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
np.save(OUT, big.astype(np.int8)); print('saved', big.shape)
