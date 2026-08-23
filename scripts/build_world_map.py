"""重建 flightclaw/ui/world.js —— 世界地圖那層底圖。

world-atlas@2 的 110m TopoJSON（Natural Earth 1:110m，public domain）解碼後投影到
等距圓柱格線並做 Douglas-Peucker 簡化，輸出一支純資料的 JS。UI 只在第一次開
「世界地圖」分頁時才載入它。

    python3 scripts/build_world_map.py [簡化門檻] [小數位數]

預設 0.3 / 2 位小數 ≈ 110KB（gzip 後約 40KB）。門檻調大檔案變小、海岸線變方。
原始檔會下載到 scripts/.cache/countries-110m.json，之後重跑就直接用快取。
"""
import json
import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "scripts", ".cache", "countries-110m.json")
OUT = os.path.join(ROOT, "flightclaw", "ui", "world.js")
SOURCE = "https://cdn.jsdelivr.net/npm/world-atlas@2/countries-110m.json"

# ISO 3166-1 numeric -> 洲別，world-atlas 的 countries-110m 就是用這組 id。
# 有了它才能一塊大陸一個顏色；只靠 objects.land 那條合併路徑做不到。
CONTINENTS = {
    "亞洲": """004 051 031 048 050 064 096 116 156 268 356 360 364 368 376 392 400 398 414
               417 418 422 458 462 496 104 524 408 512 586 275 608 634 682 702 410 144 760
               158 762 764 626 792 795 784 860 704 887""",
    "歐洲": """008 020 040 112 056 070 100 191 196 203 208 233 246 250 276 300 348 352 372
               380 428 438 440 442 470 498 492 499 528 807 578 616 620 642 643 674 688 703
               705 724 752 756 804 826""",
    "非洲": """012 024 204 072 854 108 120 132 140 148 174 178 180 262 818 226 232 748 231
               266 270 288 324 624 384 404 426 430 434 450 454 466 478 504 508 516 562 566
               646 686 694 706 710 728 729 834 768 788 800 732 894 716""",
    "北美洲": """044 084 124 188 192 214 222 304 320 332 340 388 484 558 591 630 780 840""",
    "南美洲": """032 068 076 152 170 218 238 328 600 604 740 858 862""",
    "大洋洲": """036 242 540 554 598 090 548""",
    "南極洲": """010 260""",
}
CONTINENT_BY_ID = {code: name for name, blob in CONTINENTS.items() for code in blob.split()}
# 三塊爭議地區在 world-atlas 裡沒有 ISO 數字碼，用名稱補。
CONTINENT_BY_NAME = {"N. Cyprus": "亞洲", "Somaliland": "非洲", "Kosovo": "歐洲"}


def continent_of(geom):
    cid = geom.get("id")
    if cid and cid in CONTINENT_BY_ID:
        return CONTINENT_BY_ID[cid]
    return CONTINENT_BY_NAME.get(geom.get("properties", {}).get("name"))


W, H = 1000.0, 500.0
EPS = float(sys.argv[1]) if len(sys.argv) > 1 else 0.4
NDIG = int(sys.argv[2]) if len(sys.argv) > 2 else 1

if not os.path.exists(CACHE):
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    print(f"下載 {SOURCE}")
    urllib.request.urlretrieve(SOURCE, CACHE)

topo = json.load(open(CACHE))
sx, sy = topo['transform']['scale']
tx, ty = topo['transform']['translate']

def decode(arc):
    x = y = 0
    out = []
    for dx, dy in arc:
        x += dx; y += dy
        lon = x * sx + tx; lat = y * sy + ty
        out.append(((lon + 180.0) / 360.0 * W, (90.0 - lat) / 180.0 * H))
    return out

ARCS = [decode(a) for a in topo['arcs']]

def ring_points(idxs):
    pts = []
    for i in idxs:
        a = ARCS[~i][::-1] if i < 0 else ARCS[i]
        pts.extend(a[1:] if pts else a)
    return pts

def unwrap(pts):
    """Undo antimeridian wrapping so a ring is continuous in x, then shift it
    back into [0, W).  The renderer draws the world twice side by side, so a
    ring that pokes past an edge is still covered by the neighbouring copy."""
    out = [list(pts[0])]
    for x, y in pts[1:]:
        px = out[-1][0]
        while x - px > W / 2: x -= W
        while px - x > W / 2: x += W
        out.append([x, y])
    xs = [p[0] for p in out]
    shift = -(int(min(xs) // W)) * W
    if shift:
        for p in out:
            p[0] += shift
    return [(p[0], p[1]) for p in out]


def dp(pts, eps):
    """Douglas-Peucker, iterative."""
    if len(pts) < 3:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        i, j = stack.pop()
        if j <= i + 1:
            continue
        ax, ay = pts[i]; bx, by = pts[j]
        dx, dy = bx - ax, by - ay
        norm = (dx * dx + dy * dy) ** 0.5
        best = -1.0; bi = -1
        for k in range(i + 1, j):
            px, py = pts[k]
            d = (abs(dy * px - dx * py + bx * ay - by * ax) / norm) if norm else \
                ((px - ax) ** 2 + (py - ay) ** 2) ** 0.5
            if d > best:
                best, bi = d, k
        if best > eps:
            keep[bi] = True
            stack.append((i, bi)); stack.append((bi, j))
    return [p for p, k in zip(pts, keep) if k]

def fmt(v):
    s = f'{v:.{NDIG}f}'.rstrip('0').rstrip('.')
    return s if s not in ('-0', '') else '0'

def path_of(pts, close):
    """Relative-ish absolute path, dropping repeated points."""
    d = []
    last = None
    for i, (x, y) in enumerate(pts):
        xs, ys = fmt(x), fmt(y)
        if (xs, ys) == last:
            continue
        d.append(('M' if i == 0 else 'L') + xs + ' ' + ys)
        last = (xs, ys)
    if len(d) < 2:
        return ''
    return ''.join(d) + ('Z' if close else '')

def geom_rings(g):
    t = g.get('type')
    if t == 'Polygon':
        return list(g['arcs'])
    if t == 'MultiPolygon':
        return [r for poly in g['arcs'] for r in poly]
    return []

# ---- per-continent fills, one path per landmass so the map can be coloured ----
# Country polygons rather than the dissolved `land` outline this used to emit:
# that one is a single merged shape with no idea which continent any part of it
# belongs to. Stroking these fills also replaces the old separate `borders` layer
# — a coastline arc belongs to exactly one country, so it is stroked once, and
# only the shared inland arcs get drawn twice.
continents = {}
unmapped = []
for g in topo['objects']['countries']['geometries']:
    name = continent_of(g)
    if not name:
        unmapped.append((g.get('id'), g.get('properties', {}).get('name')))
        continue
    for r in geom_rings(g):
        pts = dp(unwrap(ring_points(r)), EPS)
        if len(pts) > 3:
            continents.setdefault(name, []).append(path_of(pts, True))
if unmapped:
    raise SystemExit(f"這些國家沒有洲別對應，補進 CONTINENTS 後再跑: {unmapped}")
continent_d = {name: ''.join(paths) for name, paths in continents.items()}

total = sum(len(d) for d in continent_d.values())
for name, d in continent_d.items():
    print(f"  {name:<8}: {len(d):>7,} bytes / {len(continents[name]):>3} rings")
print(f"  {'合計':<8}: {total:>7,} bytes")

continent_js = ",\n".join(f'    "{name}": "{d}"' for name, d in continent_d.items())

with open(OUT, "w") as f:
    f.write(f"""// Auto-generated — do not edit by hand.  Rebuild: python3 scripts/build_world_map.py
// Source: world-atlas@2 countries-110m.json (Natural Earth 1:110m, public domain),
// decoded from TopoJSON, Douglas-Peucker simplified ({EPS}) and projected onto a plain
// equirectangular {int(W)}x{int(H)} grid:  x = (lon+180)/360*{int(W)},  y = (90-lat)/180*{int(H)}.
//
// `continents` carries one filled path per landmass, each built from its member
// countries' polygons. Stroking them draws every national outline: a coastline arc
// belongs to one country so it is stroked once, and only shared inland borders get
// two passes. That replaced the separate dissolved-`land` and `borders` layers.  Rings crossing the antimeridian are unwrapped, which is why a few
// x values exceed {int(W)} — the renderer draws two copies of the world side by side and
// windows into them, so the overflow is covered.
window.FLIGHTCLAW_WORLD = {{
  w: {int(W)},
  h: {int(H)},
  continents: {{
{continent_js}
  }}
}};
""")
print(f"寫入 {OUT}")
