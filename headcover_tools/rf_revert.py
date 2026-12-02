"""Back to Justin's own range finder template: undo rf_extend (the padded canvas and lengthened gusset); the 3D map
moves back with it. python rf_revert.py STUDIO_DATA"""
import json, os, sys, zlib, glob
import numpy as np
from PIL import Image
OUT = sys.argv[1]; P, R = 190, 10; W, H = 920, 591
for d in sorted(glob.glob(os.path.join(OUT, 'templates', '*range*case*'))):
    T = json.load(open(os.path.join(d, 'template.json')))
    if T.get('h') == H: continue
    for f in os.listdir(d):
        if f.endswith('.png'):
            im = Image.open(os.path.join(d, f)); im.crop((0, P, W, P + H)).save(os.path.join(d, f))
    T['w'], T['h'] = W, H
    def sy(o, *keys):
        for k in keys:
            if o and k in o and o[k] is not None: o[k] = round(o[k] - P, 2)
    sy(T.get('logo'), 'y')
    for L in T.get('logos') or []: sy(L, 'y')
    sy(T.get('stripes'), 'cy'); sy(T.get('patch'), 'cy')
    if T.get('camotext'):
        sy(T['camotext'], 'cy')
        if T['camotext'].get('camo'): T['camotext']['camo'][1] -= P
    T['notes'] = [n for n in T.get('notes', []) if 'padded' not in n]
    json.dump(T, open(os.path.join(d, 'template.json'), 'w'), indent=1); print('back to the template:', os.path.basename(d))
pd = os.path.join(OUT, 'proofs', 'range-finder-case'); PJ = json.load(open(os.path.join(pd, 'proof.json')))
if PJ['contentH'] > 800:
    k = PJ['contentW'] / (W + R); dv = round(P * k); cw, ch = round(W * k), round(H * k)
    for v in PJ['views']:
        x0, y0, w, h = v['bbox']; p = os.path.join(pd, v['uv'])
        d = np.frombuffer(zlib.decompress(open(p, 'rb').read()), np.int16).astype(np.int32).reshape(h, w, 2) & 0xffff
        U = np.cumsum(d[..., 0], 1) & 0xffff; V = np.cumsum(d[..., 1], 1) & 0xffff
        none = (U == 65535) | (V == 65535)
        U = np.where(none, 65535, np.clip(U, 0, cw - 1)); V = np.where(none, 65535, np.clip(V - dv, 0, ch - 1))
        inter = np.stack([U, V], -1); dd = inter.copy(); dd[:, 1:] = inter[:, 1:] - inter[:, :-1]
        open(p, 'wb').write(zlib.compress(dd.astype(np.int16).tobytes(), 9))
    PJ['contentW'], PJ['contentH'] = cw, ch
    json.dump(PJ, open(os.path.join(pd, 'proof.json'), 'w'), indent=1); print('proof back', cw, ch)
