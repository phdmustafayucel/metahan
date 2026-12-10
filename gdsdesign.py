"""
gdsdesign : draw metasurface layouts and export them as GDS (or straight to gpfgen).

A project is plain JSON (lengths in micrometres, angles in degrees):

    {"name": "puce_test",
     "substrate": {"kind": "chip", "w_mm": 10, "h_mm": 10, "margin_mm": 0.5}
                  or {"kind": "wafer", "inch": 4, "margin_mm": 3},
     "metasurfaces": [
        {"id": "ms1", "name": "splitter", "dose": 1.0, "label": true, "merge": true,
         "frame": {"shape": "rectangle"|"square"|"circle"|"ellipse", "cx": 0, "cy": 0, "w": 200, "h": 200},
         "fill": "inside" | "centre",
         "func": optical function, see phasefunc.py (optional),
         "lattice": {"type": "square"|"rectangular"|"hexagonal"|"oblique",
                     "px": 0.5, "py": 0.5, "gamma": 60, "ox": 0, "oy": 0},
         "atoms": [{"type": "ellipse", "x": 0, "y": 0, "w": 0.3, "h": 0.12, "angle": 30,
                    "layer": 1, "datatype": 0}, ...]}],
     "labels": {"on": true, "height": 20, "layer": 2},
     "marks": {"on": false, "size": 200, "width": 10, "layer": 3, "inset_mm": 1}}

frame.angle turns the whole metasurface around its centre; lattice.angle turns the lattice and
its atoms inside the frame. Both are optional. label_h overrides the label height.

Atom types and their size fields (micrometres):
    ellipse (w, h), circle (d), rectangle (w, h), square (w), cross (l, t),
    ring (d, di), split_ring (d, di, gap_deg), polygon (d, sides)
Every atom also has x, y (centre, relative to the lattice site), angle, layer, datatype,
and optionally n (vertices for curved outlines; automatic when absent).
"""
from __future__ import annotations

import copy
import functools
import json
import math

import numpy as np

import phasefunc as F

WAFER_MM = {2: 50.8, 3: 76.2, 4: 100.0, 6: 150.0, 8: 200.0}
FLAT_MM = {2: 15.88, 3: 22.22, 4: 32.5, 6: 57.5}          # primary flat (SEMI); 8 inch: notch
ATOM_TYPES = ("ellipse", "circle", "rectangle", "square", "cross", "ring", "split_ring", "polygon")
CURVE_TOL_UM = 0.001                                        # 1 nm chord deviation


# ----------------------------------------------------------------- atoms ---
def _n_for(r_um, n=None):
    if n:
        return int(n)
    if r_um <= CURVE_TOL_UM:
        return 8
    k = math.ceil(math.pi / math.acos(max(-1.0, 1 - CURVE_TOL_UM / r_um)))
    return int(min(max(k + (-k) % 4, 16), 256))


def _area_scale(k):
    """Radius factor that gives a regular k-gon the area of its circle, so curved
    atoms keep their exact area whatever the number of vertices."""
    return math.sqrt(2 * math.pi / (k * math.sin(2 * math.pi / k)))


def _rot(p, deg, x, y):
    if deg:
        c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
        p = p @ np.array([[c, s], [-s, c]])
    return p + (x, y)


SERIF_TYPES = ("rectangle", "square", "cross", "polygon")


def atom_polygons(a):
    """Outline(s) of one atom, in micrometres, relative to its lattice site,
    with its corner serifs if asked. Returns a list of (N x 2 array, holes list)."""
    polys = _atom_shape(a)
    if a.get("type") in SERIF_TYPES and (float(a.get("serif", 0) or 0) > 0 or float(a.get("notch", 0) or 0) > 0):
        polys = _serifs(polys, a)
    return polys


def _corner_square(p, u, s):
    """Square of side s centred on p, with one diagonal along the unit vector u
    (for a 90 degree corner its sides follow the two edges)."""
    h = s / math.sqrt(2)
    v = np.array([-u[1], u[0]])
    return np.array([p + h * u, p + h * v, p - h * u, p - h * v])


def _serifs(polys, a):
    """Optical-proximity serifs: a square added on every convex corner (shifted
    outwards by serif_o) and, if notch > 0, a square removed at every concave
    corner (shifted into the material by notch_o). Corners flatter than 150
    degrees are left alone. Sizes in micrometres."""
    import shapely
    from shapely.geometry.polygon import orient
    s, o = float(a.get("serif", 0) or 0), float(a.get("serif_o", 0) or 0)
    c, oc = float(a.get("notch", 0) or 0), float(a.get("notch_o", 0) or 0)
    out = []
    for pts, holes in polys:
        g = orient(shapely.Polygon(pts, holes), 1.0)
        P = np.asarray(g.exterior.coords[:-1])
        add, cut = [], []
        for i in range(len(P)):
            e1 = P[i] - P[i - 1]
            e2 = P[(i + 1) % len(P)] - P[i]
            n1, n2 = np.hypot(*e1), np.hypot(*e2)
            if n1 < 1e-9 or n2 < 1e-9:
                continue
            e1, e2 = e1 / n1, e2 / n2
            turn = math.atan2(e1[0] * e2[1] - e1[1] * e2[0], float(e1 @ e2))
            if abs(turn) < math.radians(30):
                continue
            u = e1 - e2
            u = u / np.hypot(*u)                   # convex: points out; concave: points into the material
            if turn > 0 and s > 0:
                add.append(shapely.Polygon(_corner_square(P[i] + o * u, u, s)))
            elif turn < 0 and c > 0:
                cut.append(shapely.Polygon(_corner_square(P[i] + oc * u, u, c)))
        if add:
            g = shapely.union_all([g] + add)
        if cut:
            g = g.difference(shapely.union_all(cut))
        parts = [q for q in getattr(g, "geoms", [g]) if q.geom_type == "Polygon" and not q.is_empty]
        if not parts:
            raise ValueError("les sérifs retirés effacent l'atome : réduisez l'encoche")
        q = max(parts, key=lambda q: q.area)       # one outline per atom keeps atoms numbered in the editor
        q = q.simplify(1e-7)
        out.append((np.asarray(q.exterior.coords[:-1]), [np.asarray(r.coords[:-1]) for r in q.interiors]))
    return out


def _atom_shape(a):
    """Outline(s) of one atom before serifs."""
    import shapely
    t = a.get("type", "ellipse")
    x, y, ang = float(a.get("x", 0)), float(a.get("y", 0)), float(a.get("angle", 0))
    n = a.get("n")
    if t in ("ellipse", "circle"):
        w = float(a["d"] if t == "circle" else a["w"])
        h = float(a["d"] if t == "circle" else a["h"])
        k = _n_for(max(w, h) / 2, n)
        th = (np.arange(k) + 0.5) * 2 * math.pi / k
        f = _area_scale(k)
        return [(_rot(np.column_stack([f * w / 2 * np.cos(th), f * h / 2 * np.sin(th)]), ang, x, y), [])]
    if t in ("rectangle", "square"):
        w = float(a["w"])
        h = float(a["w"] if t == "square" else a["h"])
        p = np.array([[-w / 2, -h / 2], [w / 2, -h / 2], [w / 2, h / 2], [-w / 2, h / 2]])
        return [(_rot(p, ang, x, y), [])]
    if t == "cross":
        l, tk = float(a["l"]), float(a["t"])
        g = shapely.union(shapely.box(-l / 2, -tk / 2, l / 2, tk / 2), shapely.box(-tk / 2, -l / 2, tk / 2, l / 2))
        return [(_rot(np.asarray(g.exterior.coords[:-1]), ang, x, y), [])]
    if t == "polygon":
        d, k = float(a["d"]), int(a.get("sides", 6))
        th = math.pi / 2 + np.arange(k) * 2 * math.pi / k
        return [(_rot(np.column_stack([d / 2 * np.cos(th), d / 2 * np.sin(th)]), ang, x, y), [])]
    if t in ("ring", "split_ring"):
        d, di = float(a["d"]), float(a["di"])
        if not 0 < di < d:
            raise ValueError("anneau : le diamètre intérieur doit être entre 0 et le diamètre extérieur")
        k = _n_for(d / 2, n)
        f = _area_scale(k)
        if t == "ring":
            th = (np.arange(k) + 0.5) * 2 * math.pi / k
            outer = np.column_stack([f * d / 2 * np.cos(th), f * d / 2 * np.sin(th)])
            inner = np.column_stack([f * di / 2 * np.cos(th), f * di / 2 * np.sin(th)])[::-1]
            return [(_rot(outer, ang, x, y), [_rot(inner, ang, x, y)])]
        gap = math.radians(float(a.get("gap_deg", 30)))
        th = np.linspace(-math.pi + gap / 2, math.pi - gap / 2, k)        # opening at -x, before rotation
        outer = np.column_stack([f * d / 2 * np.cos(th), f * d / 2 * np.sin(th)])
        inner = np.column_stack([f * di / 2 * np.cos(th[::-1]), f * di / 2 * np.sin(th[::-1])])
        return [(_rot(np.vstack([outer, inner]), ang, x, y), [])]
    raise ValueError(f"type de méta-atome inconnu : {t}")


def unit_cell(ms, merge=None):
    """Polygons of the unit cell: list of (pts, holes, layer, datatype)."""
    import shapely
    out = []
    for a in ms.get("atoms", []):
        for pts, holes in atom_polygons(a):
            out.append((pts, holes, int(a.get("layer", 1)), int(a.get("datatype", 0))))
    if not (ms.get("merge", True) if merge is None else merge):
        return out
    by = {}
    for pts, holes, l, d in out:
        by.setdefault((l, d), []).append(shapely.Polygon(pts, holes))
    merged = []
    for (l, d), geoms in by.items():
        u = shapely.union_all(geoms)
        for g in getattr(u, "geoms", [u]):
            if g.geom_type == "Polygon" and not g.is_empty:
                merged.append((np.asarray(g.exterior.coords[:-1]),
                               [np.asarray(r.coords[:-1]) for r in g.interiors], l, d))
    return merged


# --------------------------------------------------------------- lattice ---
def lattice_vectors(lat):
    t = lat.get("type", "square")
    px = float(lat.get("px", 0.5))
    if t == "square":
        return (px, 0.0), (0.0, px)
    if t == "rectangular":
        return (px, 0.0), (0.0, float(lat.get("py", px)))
    if t == "hexagonal":
        return (px, 0.0), (px / 2, px * math.sqrt(3) / 2)
    if t == "oblique":
        py, g = float(lat.get("py", px)), math.radians(float(lat.get("gamma", 60)))
        if math.sin(g) < 1e-3:
            raise ValueError("réseau oblique : l'angle doit être entre 0 et 180°")
        return (px, 0.0), (py * math.cos(g), py * math.sin(g))
    raise ValueError(f"type de réseau inconnu : {t}")


def _frame_box(fr):
    w, h = float(fr["w"]), float(fr["h"] if fr.get("shape") not in ("square", "circle") else fr["w"])
    return float(fr["cx"]) - w / 2, float(fr["cy"]) - h / 2, float(fr["cx"]) + w / 2, float(fr["cy"]) + h / 2


def frame_polygon(fr, n=256):
    x0, y0, x1, y1 = _frame_box(fr)
    if fr.get("shape") in ("circle", "ellipse"):
        th = np.arange(n) * 2 * math.pi / n
        p = np.column_stack([(x0 + x1) / 2 + (x1 - x0) / 2 * np.cos(th), (y0 + y1) / 2 + (y1 - y0) / 2 * np.sin(th)])
    else:
        p = np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]])
    return turn(p, float(fr.get("angle", 0) or 0), (fr["cx"], fr["cy"]))


def turn(p, deg, pivot):
    if not deg:
        return p
    c = np.array([float(pivot[0]), float(pivot[1])])
    return _rot(p - c, deg, *c)


def _frame_bounds(fr):
    """Upright box around the (possibly turned) frame."""
    if not float(fr.get("angle", 0) or 0):
        return _frame_box(fr)
    a = math.radians(float(fr["angle"]))
    x0, y0, x1, y1 = _frame_box(fr)
    A, B, c, s = (x1 - x0) / 2, (y1 - y0) / 2, abs(math.cos(a)), abs(math.sin(a))
    if fr.get("shape") in ("circle", "ellipse"):
        hx, hy = math.hypot(A * c, B * s), math.hypot(A * s, B * c)
    else:
        hx, hy = A * c + B * s, A * s + B * c
    cx, cy = float(fr["cx"]), float(fr["cy"])
    return cx - hx, cy - hy, cx + hx, cy + hy


def pattern_angle(ms):
    """Rotation of the atoms on the wafer, around the frame centre (degrees)."""
    return (float(ms["frame"].get("angle", 0) or 0) + float(ms["lattice"].get("angle", 0) or 0)) % 360


def placement(ms, polys=None):
    """Lattice sites kept inside the frame, as rectangular blocks
    [(x0, y0, dx, dy, nx, ny)], plus the site count. Sites are given before the
    rotation by pattern_angle(ms) around the frame centre."""
    polys = unit_cell(ms) if polys is None else polys
    if not polys:
        return [], 0
    a1, a2 = lattice_vectors(ms["lattice"])
    px = a1[0]
    if px <= 0 or a2[1] <= 0:
        raise ValueError("le pas du réseau doit être positif")
    allp = np.vstack([p for p, _, _, _ in polys])
    ax0, ay0 = allp.min(axis=0)
    ax1, ay1 = allp.max(axis=0)
    fr = ms["frame"]
    fx0, fy0, fx1, fy1 = _frame_box(fr)
    cx, cy = (fx0 + fx1) / 2, (fy0 + fy1) / 2
    A, B = (fx1 - fx0) / 2, (fy1 - fy0) / 2
    curved = fr.get("shape") in ("circle", "ellipse")
    inside = ms.get("fill", "inside") == "inside"
    ox = cx + float(ms["lattice"].get("ox", 0))
    oy = cy + float(ms["lattice"].get("oy", 0))
    j0 = math.floor((fy0 - ay1 - oy) / a2[1]) - 1
    j1 = math.ceil((fy1 - ay0 - oy) / a2[1]) + 1
    if j1 - j0 > 2_000_000:
        raise ValueError("trop de rangées : vérifiez le pas du réseau et la taille du cadre")
    rows = []
    tilt = float(ms["lattice"].get("angle", 0) or 0)
    if tilt:
        rows = _tilted_rows(tilt, curved, A, B, cx, cy, ox, oy, a1, a2, allp if inside else np.zeros((1, 2)))
        j1 = j0 - 1
    for j in range(j0, j1 + 1):
        y = oy + j * a2[1]
        xr = ox + j * a2[0]
        if inside:
            lo, hi = y + ay0, y + ay1
            if lo < fy0 - 1e-9 or hi > fy1 + 1e-9:
                continue
            if curved:
                dyy = max(abs(lo - cy), abs(hi - cy))
                if dyy > B:
                    continue
                half = A * math.sqrt(max(0.0, 1 - (dyy / B) ** 2))
                xmin, xmax = cx - half - ax0, cx + half - ax1
            else:
                xmin, xmax = fx0 - ax0, fx1 - ax1
        else:
            if y < fy0 - 1e-9 or y > fy1 + 1e-9:
                continue
            half = A * math.sqrt(max(0.0, 1 - ((y - cy) / B) ** 2)) if curved else A
            xmin, xmax = cx - half, cx + half
        i0 = math.ceil((xmin - xr) / px - 1e-9)
        i1 = math.floor((xmax - xr) / px + 1e-9)
        if i1 >= i0:
            rows.append((xr + i0 * px, y, i1 - i0 + 1))
    # merge rows that start at the same x with the same length and even spacing
    groups = {}
    for x0, y, n in rows:
        groups.setdefault((round(x0, 7), n), []).append((y, x0))
    blocks = []
    for (_, n), ys in groups.items():
        ys.sort()
        run = [ys[0]]
        for y, x0 in ys[1:]:
            if len(run) == 1 or abs((y - run[-1][0]) - (run[1][0] - run[0][0])) < 1e-7:
                run.append((y, x0))
            else:
                blocks.append(_block(run, n, px))
                run = [(y, x0)]
        blocks.append(_block(run, n, px))
    return blocks, sum(n for _, _, n in rows)


def _tilted_rows(tilt, curved, A, B, cx, cy, ox, oy, a1, a2, pts):
    """Rows of a lattice turned inside its frame: [(x0, y, n)]. Each row is the set
    of sites for which every point of pts falls in the frame."""
    import shapely
    if len(pts) > 3:
        pts = np.asarray(shapely.MultiPoint(pts).convex_hull.exterior.coords[:-1])
    c, s = math.cos(math.radians(tilt)), math.sin(math.radians(tilt))
    reach = math.hypot(A, B) + float(np.abs(pts).max())
    j = np.arange(math.floor((cy - reach - oy) / a2[1]), math.ceil((cy + reach - oy) / a2[1]) + 1)
    if len(j) > 2_000_000:
        raise ValueError("trop de rangées : vérifiez le pas du réseau et la taille du cadre")
    y = oy + j * a2[1]
    lo, hi = np.full(len(j), -np.inf), np.full(len(j), np.inf)
    with np.errstate(invalid="ignore", divide="ignore"):
        for vx, vy in pts:
            Y = y - cy + vy                                 # point (X, Y) is at (cX - sY, sX + cY) in the frame
            if curved:
                a = (c / A) ** 2 + (s / B) ** 2
                b = 2 * c * s * Y * (1 / B ** 2 - 1 / A ** 2)
                d = b * b - 4 * a * ((s * Y / A) ** 2 + (c * Y / B) ** 2 - 1)
                q = np.sqrt(d)                              # nan where the row misses the frame
                l, h = (-b - q) / (2 * a), (-b + q) / (2 * a)
            else:
                l, h = np.full(len(j), -np.inf), np.full(len(j), np.inf)
                for m, k, half in ((c, -s * Y, A), (s, c * Y, B)):
                    if abs(m) < 1e-12:
                        l = np.where(np.abs(k) <= half + 1e-9, l, np.nan)
                    else:
                        e, g = (-half - k) / m, (half - k) / m
                        l, h = np.maximum(l, np.minimum(e, g)), np.minimum(h, np.maximum(e, g))
            lo, hi = np.maximum(lo, l + cx - vx), np.minimum(hi, h + cx - vx)
        xr = ox + j * a2[0]
        i0, i1 = np.ceil((lo - xr) / a1[0] - 1e-9), np.floor((hi - xr) / a1[0] + 1e-9)
        ok = i1 >= i0
    return [(float(x + i * a1[0]), float(v), int(k - i + 1)) for x, v, i, k in zip(xr[ok], y[ok], i0[ok], i1[ok])]


MAX_SITES = 20_000_000


def sites_of(blocks):
    """All the sites of some blocks, N x 2."""
    if sum(b[4] * b[5] for b in blocks) > MAX_SITES:
        raise ValueError("métasurface trop grande pour un gradient ou une rotation : 20 millions de cellules au maximum")
    out = []
    for x0, y0, dx, dy, nx, ny in blocks:
        X, Y = np.meshgrid(x0 + np.arange(nx) * dx, y0 + np.arange(ny) * dy)
        out.append(np.column_stack([X.ravel(), Y.ravel()]))
    return np.vstack(out) if out else np.zeros((0, 2))


def site_cells(ms, xy, lut, n):
    """Index of the cell used at each site (sites before rotation)."""
    fr = ms["frame"]
    q = _rot(xy - (float(fr["cx"]), float(fr["cy"])), float(ms["lattice"].get("angle", 0) or 0), 0, 0)
    return lut[F.level(F.phase(F.active(ms), q[:, 0], q[:, 1], ms), n)]


def layout(ms, merge=None):
    """What to write for one metasurface: [(polygons of a cell, blocks or None,
    sites or None)], in wafer coordinates before rotation for blocks, plus the
    number of sites. Uniform upright metasurfaces keep their compact blocks."""
    f = F.active(ms)
    if not ms.get("atoms"):
        return [], 0
    if not f:
        polys = unit_cell(ms, merge)
        blocks, count = placement(ms, unit_cell(ms))
        return [(polys, blocks, None)], count
    atoms, lut, info = F.variants(ms)
    cells = [unit_cell(dict(ms, atoms=a), merge) for a in atoms]
    blocks, count = placement(ms, [p for a in atoms for p in unit_cell(dict(ms, atoms=a))])
    xy = sites_of(blocks)
    if not len(xy):
        return [], 0
    v = site_cells(ms, xy, lut, info["levels"])
    return [(c, None, xy[v == k]) for k, c in enumerate(cells) if (v == k).any()], count


def _block(run, n, px):
    dy = run[1][0] - run[0][0] if len(run) > 1 else 1.0
    return (run[0][1], run[0][0], px, dy, n, len(run))


# --------------------------------------------------------------- outputs ---
# 5 x 7 pixel font: every glyph is made of axis-aligned rectangles, so labels need
# no fracturing and leave no slivers. Lower case is written as upper case.
FONT = {
    "A": ".###.|#...#|#...#|#####|#...#|#...#|#...#", "B": "####.|#...#|#...#|####.|#...#|#...#|####.",
    "C": ".###.|#...#|#....|#....|#....|#...#|.###.", "D": "####.|#...#|#...#|#...#|#...#|#...#|####.",
    "E": "#####|#....|#....|####.|#....|#....|#####", "F": "#####|#....|#....|####.|#....|#....|#....",
    "G": ".###.|#...#|#....|#.###|#...#|#...#|.####", "H": "#...#|#...#|#...#|#####|#...#|#...#|#...#",
    "I": ".###.|..#..|..#..|..#..|..#..|..#..|.###.", "J": "..###|...#.|...#.|...#.|...#.|#..#.|.##..",
    "K": "#...#|#..#.|#.#..|##...|#.#..|#..#.|#...#", "L": "#....|#....|#....|#....|#....|#....|#####",
    "M": "#...#|##.##|#.#.#|#.#.#|#...#|#...#|#...#", "N": "#...#|#...#|##..#|#.#.#|#..##|#...#|#...#",
    "O": ".###.|#...#|#...#|#...#|#...#|#...#|.###.", "P": "####.|#...#|#...#|####.|#....|#....|#....",
    "Q": ".###.|#...#|#...#|#...#|#.#.#|#..#.|.##.#", "R": "####.|#...#|#...#|####.|#.#..|#..#.|#...#",
    "S": ".####|#....|#....|.###.|....#|....#|####.", "T": "#####|..#..|..#..|..#..|..#..|..#..|..#..",
    "U": "#...#|#...#|#...#|#...#|#...#|#...#|.###.", "V": "#...#|#...#|#...#|#...#|#...#|.#.#.|..#..",
    "W": "#...#|#...#|#...#|#.#.#|#.#.#|#.#.#|.#.#.", "X": "#...#|#...#|.#.#.|..#..|.#.#.|#...#|#...#",
    "Y": "#...#|#...#|.#.#.|..#..|..#..|..#..|..#..", "Z": "#####|....#|...#.|..#..|.#...|#....|#####",
    "0": ".###.|#...#|#..##|#.#.#|##..#|#...#|.###.", "1": "..#..|.##..|..#..|..#..|..#..|..#..|.###.",
    "2": ".###.|#...#|....#|...#.|..#..|.#...|#####", "3": "#####|...#.|..#..|...#.|....#|#...#|.###.",
    "4": "...#.|..##.|.#.#.|#..#.|#####|...#.|...#.", "5": "#####|#....|####.|....#|....#|#...#|.###.",
    "6": "..##.|.#...|#....|####.|#...#|#...#|.###.", "7": "#####|....#|...#.|..#..|.#...|.#...|.#...",
    "8": ".###.|#...#|#...#|.###.|#...#|#...#|.###.", "9": ".###.|#...#|#...#|.####|....#|...#.|.##..",
    "_": ".....|.....|.....|.....|.....|.....|#####", "-": ".....|.....|.....|#####|.....|.....|.....",
    ".": ".....|.....|.....|.....|.....|.##..|.##..", "+": ".....|..#..|..#..|#####|..#..|..#..|.....",
}


def text_rects(text, height, x, y):
    """Rectangles (um) writing text with the pixel font; (x, y) is the lower-left
    corner and height the letter height."""
    px = height / 7.0
    out = []
    for k, ch in enumerate(str(text).upper()):
        rows = FONT.get(ch)
        if not rows:
            continue
        ox = x + k * 6 * px
        for r, row in enumerate(rows.split("|")):
            y0 = y + (6 - r) * px
            c = 0
            while c < 5:
                if row[c] == "#":
                    c1 = c
                    while c1 < 5 and row[c1] == "#":
                        c1 += 1
                    out.append(np.array([[ox + c * px, y0], [ox + c1 * px, y0],
                                         [ox + c1 * px, y0 + px], [ox + c * px, y0 + px]]))
                    c = c1
                else:
                    c += 1
    return out


def _label_polys(project):
    lab = project.get("labels") or {}
    if not lab.get("on"):
        return []
    out = []
    h = float(lab.get("height", 20))
    for ms in project.get("metasurfaces", []):
        if not ms.get("label", True):
            continue
        x0, y0, _, _ = _frame_bounds(ms["frame"])
        hm = float(ms.get("label_h") or h)
        out += text_rects(str(ms.get("name") or ms.get("id"))[:40], hm, x0, y0 - 1.6 * hm)
    return out


def _mark_polys(project):
    mk = project.get("marks") or {}
    if not mk.get("on"):
        return []
    size, wid = float(mk.get("size", 200)), float(mk.get("width", 10))
    sub = project["substrate"]
    inset = float(mk.get("inset_mm", 1.0)) * 1000
    if sub.get("kind") == "wafer":
        r = WAFER_MM[int(sub.get("inch", 4))] * 500 - inset
        pos = [(r * 0.7, r * 0.7), (-r * 0.7, r * 0.7), (-r * 0.7, -r * 0.7), (r * 0.7, -r * 0.7)]
    else:
        hx, hy = float(sub.get("w_mm", 10)) * 500 - inset, float(sub.get("h_mm", 10)) * 500 - inset
        pos = [(hx, hy), (-hx, hy), (-hx, -hy), (hx, -hy)]
    out = []
    for x, y in pos:
        out.append(np.array([[x - size / 2, y - wid / 2], [x + size / 2, y - wid / 2], [x + size / 2, y + wid / 2], [x - size / 2, y + wid / 2]]))
        out.append(np.array([[x - wid / 2, y - size / 2], [x + wid / 2, y - size / 2], [x + wid / 2, y - wid / 2], [x - wid / 2, y - wid / 2]]))
        out.append(np.array([[x - wid / 2, y + wid / 2], [x + wid / 2, y + wid / 2], [x + wid / 2, y + size / 2], [x - wid / 2, y + size / 2]]))
    return out


def _cell_name(s, used):
    base = "".join(c if c.isalnum() or c == "_" else "_" for c in str(s))[:28] or "MS"
    name, k = base, 1
    while name in used:
        k += 1
        name = f"{base}_{k}"
    used.add(name)
    return name


def to_gds(project, path=None, only=None, substrate_outline=False):
    """Write the layout as GDS. Every metasurface becomes a cell holding array
    references (AREF) of its unit cell, so the file stays small and gpfgen
    fractures each unit cell once. only: list of metasurface ids to export."""
    import gdstk
    lib = gdstk.Library(name=str(project.get("name") or "gpfgen")[:30], unit=1e-6, precision=1e-10)
    top = lib.new_cell(_cell_name(project.get("name") or "TOP", set()))
    used = {top.name}
    stats = []
    for ms in project.get("metasurfaces", []):
        if only and ms.get("id") not in only:
            continue
        items, count = layout(ms, merge=ms.get("merge_gds", False))
        ang = pattern_angle(ms)
        # a turned metasurface is drawn upright around (0, 0), then placed with its rotation
        ox, oy = (float(ms["frame"]["cx"]), float(ms["frame"]["cy"])) if ang else (0.0, 0.0)
        if count > 5_000_000 and F.active(ms):
            raise ValueError("gradient de plus de 5 millions de cellules : exportez plutôt le GPF directement")
        base, refs = ms.get("name") or ms.get("id"), 0
        msc = lib.new_cell(_cell_name(base, used))
        for k, (polys, blocks, sites) in enumerate(items):
            unit = lib.new_cell(_cell_name(f"{str(base)[:20]}_UNIT" + (f"_{k}" if sites is not None else ""), used))
            for pts, holes, l, d in polys:
                if holes:                              # GDS has no holes: cut-line polygon
                    for p in gdstk.boolean(gdstk.Polygon(pts), [gdstk.Polygon(h) for h in holes], "not", layer=l, datatype=d):
                        unit.add(p)
                else:
                    unit.add(gdstk.Polygon(pts, layer=l, datatype=d))
            for x0, y0, dx, dy, nx, ny in blocks or ():
                msc.add(gdstk.Reference(unit, (x0 - ox, y0 - oy), columns=nx, rows=ny, spacing=(dx, dy)))
                refs += 1
            for x, y in (sites - (ox, oy)).tolist() if sites is not None else ():
                msc.add(gdstk.Reference(unit, (x, y)))
                refs += 1
        top.add(gdstk.Reference(msc, (ox, oy), rotation=math.radians(ang)))
        stats.append(dict(id=ms.get("id"), name=ms.get("name"), atoms=count * len(ms.get("atoms", [])),
                          sites=count, references=refs))
    if not only:
        lab = project.get("labels") or {}
        for p in _label_polys(project):
            top.add(gdstk.Polygon(p, layer=int(lab.get("layer", 2))))
        mk = project.get("marks") or {}
        for p in _mark_polys(project):
            top.add(gdstk.Polygon(p, layer=int(mk.get("layer", 3))))
        if substrate_outline:
            top.add(gdstk.Polygon(substrate_outline_pts(project["substrate"]), layer=99))
    if path:
        lib.write_gds(path)
    return lib, stats


def to_pattern(project, include_labels=True, include_marks=True):
    """Build a gpfgen Pattern directly (dose per metasurface, unit cells shared)."""
    import gpfgen as G
    pat = G.Pattern()
    for ms in project.get("metasurfaces", []):
        ang, dose = pattern_angle(ms), float(ms.get("dose", 1.0))
        pivot = (float(ms["frame"]["cx"]), float(ms["frame"]["cy"]))
        for polys, blocks, sites in layout(ms)[0]:
            if sites is None and not blocks:
                continue
            cell = G.Pattern()
            for pts, holes, _, _ in polys:
                pts, holes = turn(pts, ang, (0, 0)), [turn(h, ang, (0, 0)) for h in holes]
                if holes:
                    import shapely
                    cell.add_geometry(shapely.Polygon(pts, holes), dose)
                else:
                    cell.polygon(pts, dose)
            if sites is None and not ang:
                for x0, y0, dx, dy, nx, ny in blocks:
                    pat.add_array(cell, (x0, y0), (dx, dy), (nx, ny))
            else:
                pat.add_sites(cell, turn(sites_of(blocks) if sites is None else sites, ang, pivot))
    if include_labels:
        for p in _label_polys(project):
            pat.polygon(p, 1.0)
    if include_marks:
        for p in _mark_polys(project):
            pat.polygon(p, 1.0)
    return pat


# ---------------------------------------------------------------- checks ---
def substrate_outline_pts(sub, n=360):
    if sub.get("kind") == "wafer":
        inch = int(sub.get("inch", 4))
        r = WAFER_MM[inch] * 500
        th = np.arange(n) * 2 * math.pi / n
        circ = np.column_stack([r * np.cos(th), r * np.sin(th)])
        flat = FLAT_MM.get(inch)
        if flat:                                   # primary flat at the bottom
            yf = -math.sqrt(max(r * r - (flat * 500) ** 2, 0))
            t0 = math.asin(yf / r)
            th2 = np.linspace(t0, math.pi - t0, n)
            circ = np.column_stack([r * np.cos(th2), r * np.sin(th2)])
        return circ
    w, h = float(sub.get("w_mm", 10)) * 1000, float(sub.get("h_mm", 10)) * 1000
    return np.array([[-w / 2, -h / 2], [w / 2, -h / 2], [w / 2, h / 2], [-w / 2, h / 2]])


def _neighbours(a1, a2):
    return [(i * a1[0] + j * a2[0], i * a1[1] + j * a2[1]) for i in (-1, 0, 1) for j in (-1, 0, 1) if i or j]


def _round_polys(polys):
    return [dict(pts=np.round(p, 6).tolist(), holes=[np.round(h, 6).tolist() for h in hs]) for p, hs, _, _ in polys]


@functools.lru_cache(maxsize=64)
def isotropic(atoms_key):
    """True when the cell is unchanged by a turn of 120, 90 or 72 degrees (3-, 4- or 5-fold symmetry;
    a circle has them all). Such a cell has the same response for every polarisation at normal
    incidence, so turning it gives no geometric phase."""
    import shapely
    atoms = json.loads(atoms_key)
    def shape(a):
        return shapely.union_all([shapely.Polygon(p, h) for p, h, _, _ in unit_cell(dict(atoms=a))])
    base = shape(atoms)
    if not base.area:
        return False
    return any(base.symmetric_difference(shape(F.turned(atoms, d))).area < 0.02 * base.area for d in (120, 90, 72))


@functools.lru_cache(maxsize=32)
def _func_check(key):
    """Checks of a metasurface with an optical function (frame centred on 0)."""
    import shapely
    from shapely.affinity import translate
    ms = json.loads(key)
    f = F.active(ms)
    atoms, lut, info = F.variants(ms)
    cells = [unit_cell(dict(ms, atoms=a)) for a in atoms]
    blocks, count = placement(ms, [p for c in cells for p in c])
    a1, a2 = lattice_vectors(ms["lattice"])
    U = np.array([shapely.union_all([shapely.Polygon(p, h) for p, h, _, _ in c]) for c in cells])
    warn = []
    # closest approach over every pair of different neighbours
    near = [(i, j) for i, j in _neighbours(a1, a2) if j > 1e-12 or (abs(j) <= 1e-12 and i > 0)]
    moved = np.array([[translate(u, dx, dy) for u in U] for dx, dy in near])
    D = shapely.distance(U[None, :, None], moved[:, None, :])
    same = float(min(np.diagonal(d).min() for d in D))
    if D.min() <= 1e-9 < same:
        warn.append("deux cellules voisines différentes peuvent se toucher : augmentez le pas ou réduisez les atomes")
    # how often each cell is used, and how fast the phase varies
    x0, y0, x1, y1 = _frame_box(ms["frame"])
    X, Y = np.meshgrid(np.linspace(x0, x1, 301), np.linspace(y0, y1, 301))
    if ms["frame"].get("shape") in ("circle", "ellipse"):
        m = (X / x1) ** 2 + (Y / y1) ** 2 <= 1
        X, Y = X[m], Y[m]
    X, Y = X.ravel(), Y.ravel()
    v = lut[F.level(F.phase(f, X, Y, ms), info["levels"])]
    share = np.bincount(v, minlength=len(cells)) / len(v)
    fill = float(share @ shapely.area(U)) / abs(a1[0] * a2[1] - a1[1] * a2[0])
    if f["kind"] != "hologram":
        step = max(float(np.abs(F.smooth_phase(f, X + dx, Y + dy) - F.smooth_phase(f, X, Y)).max()) for dx, dy in (a1, a2))
        info["max_step_deg"] = math.degrees(step)
        if step > math.pi:
            warn.append("la phase varie trop vite au bord pour ce pas (plus de 180° entre deux cellules) : "
                        "réduisez le pas, l'angle ou le diamètre, ou allongez la focale")
    errors = []
    if f.get("mode", "rotation") == "rotation":
        if isotropic(json.dumps(ms["atoms"], sort_keys=True)):
            errors.append("orienter ces atomes ne change rien (forme symétrique comme un cercle ou un carré) : "
                          "prenez un rectangle ou une ellipse, ou la phase par la taille des atomes")
    elif info["phase_error_deg"] > 30:
        warn.append(f"la table ne couvre pas toutes les phases : erreur jusqu'à {info['phase_error_deg']:.0f}°")
    return dict(blocks=blocks, sites=count, variants=[_round_polys(c) for c in cells], fill=fill, gap=same if D.min() <= 1e-9 else float(D.min()),
                info=info, warnings=warn, errors=errors)


def view(ms, box, px):
    """Part of a metasurface with an optical function, for the screen. box: region
    in pattern coordinates around the frame centre. Returns the cells in it, or a
    phase map of at most px points per side when there are too many."""
    ms = dict(ms, name="", id="", dose=1, frame=dict(ms["frame"], cx=0, cy=0, angle=0))
    f = F.active(ms)
    x0, y0, x1, y1 = (float(v) for v in box)
    _, lut, info = F.variants(ms)
    if px <= 0:
        out = []
        for bx, by, dx, dy, nx, ny in _func_check(json.dumps(ms, sort_keys=True))["blocks"]:
            i0, i1 = max(0, math.ceil((x0 - bx) / dx)), min(nx - 1, math.floor((x1 - bx) / dx))
            j0, j1 = max(0, math.ceil((y0 - by) / dy)), min(ny - 1, math.floor((y1 - by) / dy))
            if i1 >= i0 and j1 >= j0:
                out.append((bx + i0 * dx, by + j0 * dy, dx, dy, i1 - i0 + 1, j1 - j0 + 1))
        if sum(b[4] * b[5] for b in out) > 60000:
            raise ValueError("trop de cellules dans la vue")
        xy = sites_of(out)
        v = site_cells(ms, xy, lut, info["levels"]) if len(xy) else np.zeros(0, int)
        return dict(cells=[np.round(xy[v == k], 5).ravel().tolist() for k in range(int(lut.max()) + 1)])
    import base64
    k = min(int(px), 500) / max(x1 - x0, y1 - y0)
    w, h = max(1, round((x1 - x0) * k)), max(1, round((y1 - y0) * k))
    rng, acc = np.random.default_rng(0), np.zeros((h, w), complex)
    for _ in range(6):                               # averaged, so fringes finer than a pixel turn grey
        X = x0 + (np.arange(w) + rng.random((h, w))) * (x1 - x0) / w
        Y = y1 - (np.arange(h)[:, None] + rng.random((h, w))) * (y1 - y0) / h
        q = _rot(np.column_stack([X.ravel(), Y.ravel()]), float(ms["lattice"].get("angle", 0) or 0), 0, 0)
        acc += np.exp(1j * F.phase(f, q[:, 0], q[:, 1], ms)).reshape(h, w)
    ph = (np.mod(np.angle(acc), F.TAU) / F.TAU * 255).astype(np.uint8)
    mag = (np.clip((np.abs(acc) / 6 - 0.45) / 0.4, 0, 1) * 255).astype(np.uint8)
    return dict(w=w, h=h, phase=base64.b64encode(ph.tobytes()).decode(), mag=base64.b64encode(mag.tobytes()).decode())


def check(project):
    """Per metasurface: counts, fill factor, gaps, and a list of warnings."""
    import shapely
    from shapely.affinity import translate
    sub = shapely.Polygon(substrate_outline_pts(project["substrate"]))
    margin = float(project["substrate"].get("margin_mm", 0)) * 1000
    usable = sub.buffer(-margin) if margin else sub
    res, frames = [], []
    for ms in project.get("metasurfaces", []):
        out = dict(id=ms.get("id"), warnings=[], errors=[], notes=[])
        try:
            out["isotropic"] = bool(ms.get("atoms")) and isotropic(json.dumps(ms["atoms"], sort_keys=True))
        except Exception:
            pass
        try:
            raw = unit_cell(ms, merge=False)
            polys = unit_cell(ms)
            blocks, sites = placement(ms, polys)
            a1, a2 = lattice_vectors(ms["lattice"])
            fn = _func_check(json.dumps(dict(ms, name="", id="", dose=1, frame=dict(ms["frame"], cx=0, cy=0, angle=0)),
                                        sort_keys=True)) if F.active(ms) and polys else None
            if fn:
                blocks, sites = fn["blocks"], fn["sites"]
        except Exception as e:                       # shown next to the metasurface
            out["errors"].append(str(e))
            res.append(out)
            continue
        fr = shapely.Polygon(frame_polygon(ms["frame"]))
        frames.append((ms, fr))
        cellA = abs(a1[0] * a2[1] - a1[1] * a2[0])
        U = shapely.union_all([shapely.Polygon(p, h) for p, h, _, _ in polys]) if polys else shapely.Polygon()
        out.update(sites=sites, atoms=sites * len(ms.get("atoms", [])), blocks=len(blocks),
                   fill=U.area / cellA if cellA else 0,
                   unit=[dict(pts=np.round(p, 6).tolist(), holes=[np.round(h, 6).tolist() for h in hs], layer=l, datatype=d)
                         for p, hs, l, d in polys],
                   raw=[dict(pts=np.round(p, 6).tolist(), layer=l) for p, _, l, _ in raw],
                   blocks_list=[[round(v, 7) for v in b] for b in blocks],
                   a1=a1, a2=a2, rot=pattern_angle(ms))
        if fn:                                       # the sites are fetched by the viewer, part by part
            out.update(variants=fn["variants"], fill=fn["fill"], blocks_list=[], func=fn["info"])
            out["warnings"] += fn["warnings"]
            out["errors"] += fn["errors"]
        rg = [shapely.Polygon(p, h) for p, h, _, _ in raw]
        over = [(i, j) for i in range(len(rg)) for j in range(i) if rg[i].intersection(rg[j]).area > 1e-12]
        if over:
            msg = "atomes " + ", ".join(f"{j + 1} et {i + 1}" for i, j in over) + " se chevauchent"
            (out["notes"].append(msg + " : ils seront fusionnés (exposés une fois)") if ms.get("merge", True)
             else out["warnings"].append(msg + " : la zone commune sera exposée deux fois"))
        if not U.is_empty:
            g = fn["gap"] if fn else min(U.distance(translate(U, dx, dy)) for dx, dy in _neighbours(a1, a2))
            out["gap_neighbour_nm"] = g * 1000
            if g <= 1e-9:
                out["errors"].append("les atomes touchent ou débordent sur la cellule voisine")
            inner = [rg[i].distance(rg[j]) for i in range(len(rg)) for j in range(i) if (i, j) not in over]
            if inner:
                out["gap_inside_nm"] = min(inner) * 1000
            widths = [2 * g_.area / g_.length * 1000 for g_ in rg if g_.length]
            out["thinnest_nm"] = min(widths) if widths else 0
        for k, at in enumerate(ms.get("atoms", [])):
            sz = [float(at.get(key, 0) or 0) for key in ("serif", "notch")]
            if at.get("type") in SERIF_TYPES and any(0 < v < 0.02 for v in sz):
                out["warnings"].append(f"atome {k + 1} : sérif ou encoche de moins de 20 nm, à peine résolu avec un pas de faisceau de 10 nm")
        if sites == 0:
            out["warnings"].append("aucun site dans le cadre : agrandissez le cadre ou réduisez le pas")
        if not usable.contains(fr):
            out["warnings"].append("le cadre dépasse la zone utile du substrat")
        res.append(out)
    for i in range(len(frames)):
        for j in range(i):
            if frames[i][1].intersects(frames[j][1]):
                for r in res:
                    if r["id"] == frames[i][0].get("id"):
                        r["warnings"].append(f"recouvre « {frames[j][0].get('name')} »")
    return res


def set_atom_gap(ms, i, j, gap_um, direction="line"):
    """Move atom j so that its edge-to-edge distance to atom i is gap_um, along
    the line between their centres ('line') or along x / y. Returns (x, y)."""
    import shapely
    from shapely.affinity import translate
    atoms = ms["atoms"]
    A = shapely.union_all([shapely.Polygon(p, h) for p, h in atom_polygons(atoms[i])])
    B0 = shapely.union_all([shapely.Polygon(p, h) for p, h in atom_polygons(atoms[j])])
    bx, by = float(atoms[j].get("x", 0)), float(atoms[j].get("y", 0))
    if direction == "x":
        u = (1.0 if bx >= atoms[i].get("x", 0) else -1.0, 0.0)
    elif direction == "y":
        u = (0.0, 1.0 if by >= atoms[i].get("y", 0) else -1.0)
    else:
        vx, vy = bx - float(atoms[i].get("x", 0)), by - float(atoms[i].get("y", 0))
        nrm = math.hypot(vx, vy) or 1.0
        u = (vx / nrm, vy / nrm) if math.hypot(vx, vy) else (1.0, 0.0)

    def signed(t):                   # >0: distance, <0: overlap (grows as t falls)
        B = translate(B0, u[0] * t, u[1] * t)
        inter = A.intersection(B).area
        return -math.sqrt(inter) if inter > 0 else A.distance(B)

    # Only move along u away from A (t > 0) or back towards it, never past the
    # point where both centres line up, so the function stays monotonic.
    ax, ay = float(atoms[i].get("x", 0)), float(atoms[i].get("y", 0))
    tc = -((bx - ax) * u[0] + (by - ay) * u[1])
    if signed(0.0) < gap_um:
        lo, hi = 0.0, 0.01
        while signed(hi) < gap_um and hi < 1e4:
            hi *= 2
    else:
        lo, hi = tc, 0.0
        if signed(lo) > gap_um:
            raise ValueError("écart impossible dans cette direction")
    for _ in range(80):
        mid = (lo + hi) / 2
        if signed(mid) < gap_um:
            lo = mid
        else:
            hi = mid
    t = (lo + hi) / 2
    return bx + u[0] * t, by + u[1] * t


def example_project():
    """A small starting project: one chip, two metasurfaces."""
    return {
        "name": "nouvelle_puce",
        "substrate": {"kind": "chip", "w_mm": 10, "h_mm": 10, "margin_mm": 0.5},
        "labels": {"on": True, "height": 20, "layer": 2},
        "marks": {"on": False, "size": 200, "width": 10, "layer": 3, "inset_mm": 1},
        "metasurfaces": [],
    }


def clone(x):
    return copy.deepcopy(x)
