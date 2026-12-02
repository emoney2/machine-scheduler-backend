"""3D proofs: a pixel whose map lands just outside the cut pieces (a notch, the edge) shows the page's white. Move those
to the nearest point on the piece. python uv_inside.py STUDIO_DATA proof_id template_id [max_px]"""
import json, os, sys, zlib
import numpy as np
from PIL import Image
from scipy import ndimage
OUT, PID, TID = sys.argv[1:4]; MAXD = float(sys.argv[4]) if len(sys.argv) > 4 else 25
pd = os.path.join(OUT, 'proofs', PID); P = json.load(open(os.path.join(pd, 'proof.json')))
T = json.load(open(os.path.join(OUT, 'templates', TID, 'template.json')))
fr = np.asarray(Image.open(os.path.join(OUT, 'templates', TID, T.get('frame', 'frame.png'))).convert('RGBA'))
inside = fr[..., 3] < 200   # the pieces (the frame is clear over them; cut lines are part of the edge)
H, W = inside.shape
dist, (iy, ix) = ndimage.distance_transform_edt(~inside, return_indices=True)
sx, sy = W / P['contentW'], H / P['contentH']
tot = 0
for v in P['views']:
    x0, y0, w, h = v['bbox']; p = os.path.join(pd, v['uv'])
    d = np.frombuffer(zlib.decompress(open(p, 'rb').read()), np.int16).astype(np.int32).reshape(h, w, 2) & 0xffff
    U = np.cumsum(d[..., 0], 1) & 0xffff; V = np.cumsum(d[..., 1], 1) & 0xffff
    ok = (U != 65535) & (V != 65535)
    fx = np.clip((U * sx).astype(int), 0, W - 1); fy = np.clip((V * sy).astype(int), 0, H - 1)
    bad = ok & ~inside[fy, fx] & (dist[fy, fx] <= MAXD)
    n = int(bad.sum())
    if not n: continue
    U = np.where(bad, ((ix[fy, fx] + 0.5) / sx).astype(np.int32), U); V = np.where(bad, ((iy[fy, fx] + 0.5) / sy).astype(np.int32), V)
    inter = np.stack([U, V], -1); dd = inter.copy(); dd[:, 1:] = inter[:, 1:] - inter[:, :-1]
    open(p, 'wb').write(zlib.compress(dd.astype(np.int16).tobytes(), 9)); tot += n
print(PID, 'moved onto the pieces:', tot)
