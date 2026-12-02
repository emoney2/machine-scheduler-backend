"""Range Finder 3D proof, rebuilt from Justin's RangeFinder3Draw.psd with its own logic: each clipped smart object over
its grey base, placed by its warp and its full transform (rotated and perspective placements included, uvmap_quad).
The magnet circles are left off (plain lining); the 26% multiply shadow is kept as a soft shadow.
python -m headcover_tools.rf3d_rebuild RangeFinder3Draw.psd OUT_DIR"""
import sys, numpy as np
from . import proof, uvmap_quad
proof.uvmap.map_layer = uvmap_quad.map_layer
_parse = proof.parse
def _parse2(p):
    W, H, L = _parse(p); keep = []
    for x in L:
        if x['blend'].strip() == 'fdiv' and not x['clip']:
            continue
        if x['blend'].strip() == 'mul' and not x['clip'] and b'SoLE' not in x['extra'] and 0 in x['data']:
            d = x['data']; lum = (d[0].astype(float) + d[1] + d[2]) / 3
            a = d.get(-1, np.full_like(d[0], 255)).astype(float) * (x['op'] / 255)
            z = np.zeros_like(d[0]); x['data'] = {0: z, 1: z, 2: z, -1: np.round(a * (1 - lum / 255)).astype(np.uint8)}
            x['blend'] = 'norm'; x['op'] = 255
        keep.append(x)
    return W, H, keep
proof.parse = _parse2
if __name__ == '__main__':
    proof.build(sys.argv[1], sys.argv[2], 'Range Finder Case')
