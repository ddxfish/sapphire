"""Turn our map (house.npz) into the form Nav2 loads.

    python map2ros.py MAP.npz OUT        writes OUT.pgm and OUT.yaml   (any env with numpy)

Same frame as our map: x = the car's first heading, y = to its left, metres. Cells are 50 mm
(two of ours a side): a wall if at least TWO of the four are one, floor if any was seen, else unknown.
A wall is what mapper.walls() says, the same as the page draws: what a person sees is what Nav2 plans on.
(It was "any one of the four, evidence 2": every wall half a cell fatter on each side and faint specks
nobody could see on the page. A 0.85 m doorway read 0.42 m and a 0.28 m car was refused it, 2026-12-24.)
"""
import os, sys
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mapper as mp
SIZE, RES, ORG = mp.SIZE, mp.RES, mp.ORG
z = np.load(sys.argv[1])
L, seen = z["L"], np.unpackbits(z["seen"]).astype(bool).reshape(SIZE, SIZE)
ii, jj = np.nonzero(seen)
i0, j0 = max(ii.min() - 8, 0) // 2 * 2, max(jj.min() - 8, 0) // 2 * 2
i1, j1 = min(ii.max() + 8, SIZE - 1) // 2 * 2 + 1, min(jj.max() + 8, SIZE - 1) // 2 * 2 + 1
four = lambda a: a[i0:i1 + 1, j0:j1 + 1].reshape((i1 - i0 + 1) // 2, 2, (j1 - j0 + 1) // 2, 2).sum((1, 3))
wall, floor = four(mp.walls(L)) >= 2, four(seen) >= 1         # walls as mapper.walls gives them: what the page draws, without the dots
img = np.full(wall.shape, 205, np.uint8)         # unknown
img[floor] = 254
img[wall] = 0
img = img.T[:, ::-1]                             # ROS: columns run along x, rows run down from the largest y
out = sys.argv[2]
with open(out + ".pgm", "wb") as f:
    f.write(b"P5\n%d %d\n255\n" % (img.shape[1], img.shape[0]) + np.ascontiguousarray(img).tobytes())
origin = ((ORG - i1 - 1) * RES / 1000, (ORG - j1 - 1) * RES / 1000)
open(out + ".yaml", "w").write(f"image: {os.path.basename(out)}.pgm\nmode: trinary\nresolution: 0.05\n"
                               f"origin: [{origin[0]:.3f}, {origin[1]:.3f}, 0]\nnegate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.25\n")
print(f"{img.shape[1]} x {img.shape[0]} cells of 50 mm, origin {origin[0]:.2f}, {origin[1]:.2f} m -> {out}.pgm / .yaml")
