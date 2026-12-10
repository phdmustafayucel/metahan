#!/usr/bin/env python3
"""
gpfgen : generate Raith EBPG pattern files (GPF) from Python geometry or GDS.

Independent implementation. The binary layout (header, field index, polygon
primitive records) follows what the open-source Freebeam converter from Yale
writes for UPG pattern generators (GPF version string "1.46UPG").

Units
-----
Design coordinates are in micrometres. Internally everything is an integer
number of sub-field LSBs (u). With the default main-field LSB of 1 nm,
1 u = 0.5 nm.

Quick use
---------
    from gpfgen import Pattern, Settings
    p = Pattern()
    p.circle(0, 0, 0.1, dose=1.0)
    p.rect(1, 1, 0.3, 0.2, dose=1.2)
    report = p.write_gpf("test.gpf", Settings(bss_nm=2, field_um=500))

    python gpfgen.py gds in.gds -o out.gpf --cell TOP --dose 1/0=1.0
    python gpfgen.py info out.gpf
    python gpfgen.py plot out.gpf -o out.png
"""
from __future__ import annotations

import argparse
import datetime
import math
import struct
import sys
import zlib
from collections import Counter, defaultdict
from dataclasses import dataclass, field as dfield

import numpy as np

__version__ = "0.6.0"

# --------------------------------------------------------------------------
# Format constants
# --------------------------------------------------------------------------
TITLE = "Generic Pattern Format, \xa9 RAITH nanofabrication".encode("latin-1")
HEADER_SIZE = 512
USER_HEADER_SIZE = 512
MAIN_BITS = 20
SUB_BITS = 14
MAIN_MID = 1 << (MAIN_BITS - 1)
NOMINAL_FREQ = 0x80000000          # clock value for relative dose 1.0

IC_MAIN_X, IC_MAIN_Y = 0x02, 0x04
IC_BASE, IC_HEIGHT = 0x06, 0x08
IC_OFFSET_X, IC_OFFSET_Y = 0x0A, 0x0C
IC_FREQ_MSW, IC_FREQ_LSW, IC_MSF = 0x0D, 0x0E, 0x0F
IC_SHIFT_LT, IC_SHIFT_RB = 0x12, 0x14
IC_REP1_X, IC_REP1_Y, IC_REP2_X, IC_REP2_Y = 0x22, 0x24, 0x26, 0x28
IC_REP1_CNT, IC_REP2_CNT = 0x29, 0x30
IC_POLYGON = 0x4D
IC_ACTIVATE = 0xF0
IC_MOVESTAGE = 0xF2
IC_NAMES = {
    IC_MAIN_X: "MAIN_X", IC_MAIN_Y: "MAIN_Y", IC_BASE: "BASE",
    IC_HEIGHT: "HEIGHT", IC_OFFSET_X: "OFFSET_X", IC_OFFSET_Y: "OFFSET_Y",
    IC_FREQ_MSW: "FREQ_MSW", IC_FREQ_LSW: "FREQ_LSW", IC_MSF: "MSF",
    IC_SHIFT_LT: "SHIFT_LT", IC_SHIFT_RB: "SHIFT_RB",
    IC_REP1_X: "MAINREP1_X", IC_REP1_Y: "MAINREP1_Y",
    IC_REP2_X: "MAINREP2_X", IC_REP2_Y: "MAINREP2_Y",
    IC_REP1_CNT: "MAINREP1_CNT", IC_REP2_CNT: "MAINREP2_CNT",
    IC_POLYGON: "POLYGON", IC_ACTIVATE: "ACTIVATE", IC_MOVESTAGE: "MOVESTAGE",
}

SHAPE_TRAPEZIUM, SHAPE_POLYGON = 1, 11          # ShapeID in ACTIVATE record
SHAPE_NAMES = {1: "trapezium", 4: "circle", 5: "cube", 6: "repeat", 10: "ellipse",
               11: "polygon", 12: "path"}
IC_ZIP = 0x90                      # header of a zlib-compressed block of records
ZIP_BLOCK_WORDS = 0x400000         # records per compressed block (as BEAMER writes)
SHAPETYPE_TRAPEZIUM, SHAPETYPE_POLYGON = 1 << 0, 1 << 10   # header bit mask
POLYGON_CLEAR = 0x01
ACT_POLY_OUTLINE = 1 << 0
ACT_MAINREP1, ACT_MAINREP2 = 1 << 10, 1 << 11
ACT_LT90, ACT_RB90, ACT_ORIENT_Y = 1 << 2, 1 << 3, 1 << 17
SUBFIELD_PLACEMENT_LOWERLEFT = 2
MAINFIELD_PLACEMENT_FLOATING = 1
FRACTURE_STYLE = 0x00000003 | 0x10000000      # sub-field fracture, high resolution

# Big-endian, packed. Field names in file order.
_HDR_FMT = ">80s8s4d4I2Q4I12I9QI2Q"
_HDR_NAMES = [
    "Title", "Version",
    "MainFieldResolutionX", "MainFieldResolutionY",
    "SubFieldResolutionX", "SubFieldResolutionY",
    "ResolutionX", "ResolutionY", "BeamStepSizeX", "BeamStepSizeY",
    "PatternSizeX", "PatternSizeY",
    "MainFieldSizeX", "MainFieldSizeY", "SubFieldSizeX", "SubFieldSizeY",
    "HighTension", "ShapeTypes", "SubFieldPlacement", "NrMainFields",
    "MainFieldPlacement", "FractureStyle", "NrMainFieldBits",
    "NrSubFieldBits", "WorkLevel", "MinFreqFactor", "MaxFreqFactor",
    "NrFreqFactors",
    "PixelTime", "FileSize", "HeaderOffset", "IndexOffset",
    "StructureOffset", "SequenceSize", "MarkerOffset", "StructureSize",
    "MarkerSize",
    "RefFreqFactor", "LargestZipBlockSize", "DoseMappingOffset",
]
_USER_FMT = ">80s16s16s48s48s48s"
_USER_NAMES = ["PatternName", "CreateDate", "CreateTime", "ConverterName",
               "ConverterVersion", "SourceFormat"]
_INDEX_FMT = ">3d3Q"          # offset X, Y, Z (um), StartData, EndData, Flags
_INDEX_SIZE = struct.calcsize(_INDEX_FMT)


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------
@dataclass
class Settings:
    """Defaults follow the BEAMER files written for the CMi EBPG5200: 0.5 nm main and
    sub-field LSB, 520 um main field, 4.52 um sub-field, compressed record blocks."""
    bss_nm: float = 2.0            # beam step size
    main_lsb_nm: float = 0.5       # main-field DAC LSB
    sub_lsb_nm: float | None = None   # sub-field LSB; None = same as the main LSB
    field_um: float = 520.0        # main-field (block) size
    balance_fields: bool = False   # False: square fields of exactly field_um, as BEAMER;
                                   # True: fields shrunk to fit the pattern
    subfield_um: float = 4.52      # sub-field size
    max_deflection_um: float = 4.6  # hard cap on the sub-field deflection
    voltage_kv: int = 100
    version: str = "1.46 UPG"      # GPF version string written in the header
    shape_types: int = 0x800       # header mask, as BEAMER sets it for polygons
    resolution: int = 10           # unit of field and pattern sizes in the header, in main
                                   # LSB (BEAMER: 10, i.e. 5 nm)
    simplify_nm: float = 1.0       # vertices removed while the outline moves less than
                                   # this (lighter file); 0 = keep every vertex
    compress: bool = True          # zlib blocks, as BEAMER; False = plain records
    close_polygons: bool = True    # repeat the first vertex at the end, as BEAMER does
    extent_um: tuple | None = None  # (llx, lly, urx, ury); None = auto bbox
    convex_tol_nm: float = 0.5     # dents below this are closed (convex hull)
    array_mode: str = "subfield"   # "subfield": every instance written, grouped by
                                   #   sub-field like BEAMER (default);
                                   # "repeat": one record group per unit piece and field
                                   #   with repeat vectors (tiny file, experimental);
                                   # "explicit": slow reference path, small arrays only
    # Proximity effect correction (dose modulation). Off while pec_beta_um is None.
    pec_beta_um: float | None = None   # backscatter range
    pec_eta: float = 0.6               # backscattered / forward energy ratio
    pec_alpha_nm: float = 10.0         # forward-scatter range
    pec_ref_density: float | None = None   # density that keeps dose 1.0; None = the
                                           # least-corrected (densest) piece keeps its dose
    pec_dose_step: float = 0.01        # doses are rounded to classes this far apart
    name: str = ""
    source_format: str = "PYTHON"

    # derived (filled by validate). Lengths in u = sub-field LSB.
    sfr_nm: float = dfield(init=False, default=0.5)
    mr: int = dfield(init=False, default=1)        # main LSB in u
    bss_u: int = dfield(init=False, default=4)
    sfs_u: int = dfield(init=False, default=9040)
    field_u: int = dfield(init=False, default=1040000)
    maxdef_u: int = dfield(init=False, default=9200)

    def validate(self):
        self.sfr_nm = self.sub_lsb_nm or self.main_lsb_nm
        mr = self.main_lsb_nm / self.sfr_nm
        if abs(mr - round(mr)) > 1e-9 or mr < 1:
            raise ValueError("main_lsb_nm must be a multiple of sub_lsb_nm")
        self.mr = int(round(mr))
        r = self.bss_nm / self.main_lsb_nm
        if abs(r - round(r)) > 1e-9 or r < 1:
            raise ValueError("bss_nm must be a positive multiple of main_lsb_nm")
        self.bss_u = int(round(self.bss_nm / self.sfr_nm))
        g = self.grid_u
        q = self.bss_u * self.mr // math.gcd(self.bss_u, self.mr)
        self.sfs_u = int(round(self.subfield_um * 1000 / self.sfr_nm / q)) * q
        self.field_u = int(round(self.field_um * 1000 / self.sfr_nm / g)) * g
        self.maxdef_u = int(min(self.sfs_u * 1.02,
                                self.max_deflection_um * 1000 / self.sfr_nm))
        if self.sfs_u > self.maxdef_u:
            raise ValueError("subfield_um exceeds max_deflection_um")
        if self.maxdef_u >= (1 << SUB_BITS):
            raise ValueError("sub-field exceeds the 14-bit sub-field DAC range; "
                             "reduce subfield_um or use a larger sub_lsb_nm")
        if self.sfs_u < 10 * self.bss_u:
            raise ValueError("subfield must be larger than 10 beam steps")
        max_field_u = (1 << MAIN_BITS) * self.mr
        if self.field_u > max_field_u:
            raise ValueError(
                "field_um too large for the 20-bit main DAC: max is "
                f"{max_field_u * self.sfr_nm / 1000:.1f} um "
                f"at main_lsb_nm={self.main_lsb_nm}")
        return self

    @property
    def grid_u(self):
        """Grid for extents and field size: multiple of bss, of two main LSBs and of the
        header size unit."""
        g = self.bss_u
        for m in (2 * self.mr, self.resolution * self.mr):
            g = g * m // math.gcd(g, m)
        return g

    def um(self, u):
        return u * self.sfr_nm / 1000.0

    def u(self, um):
        return um * 1000.0 / self.sfr_nm


# --------------------------------------------------------------------------
# Integer polygon helpers
# --------------------------------------------------------------------------
def _clean(pts):
    """Remove duplicate and collinear vertices. pts: list of (int, int)."""
    out = []
    for p in pts:
        if not out or p != out[-1]:
            out.append(p)
    while len(out) > 1 and out[0] == out[-1]:
        out.pop()
    changed = True
    while changed and len(out) >= 3:
        changed = False
        n = len(out)
        for i in range(n):
            a, b, c = out[i - 1], out[i], out[(i + 1) % n]
            if (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]) == 0:
                del out[i]
                changed = True
                break
    return out


def _area2(pts):
    s = 0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return s


def _ccw(pts):
    return pts if _area2(pts) > 0 else pts[::-1]


def _is_convex(pts):
    """Strictly convex test for a CCW, cleaned polygon."""
    n = len(pts)
    if n < 3:
        return False
    for i in range(n):
        a, b, c = pts[i - 1], pts[i], pts[(i + 1) % n]
        if (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]) <= 0:
            return False
    # winding number must be 1 (reject self-intersecting star shapes)
    ang = 0.0
    for i in range(n):
        a, b, c = pts[i - 1], pts[i], pts[(i + 1) % n]
        ang += math.atan2((b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]),
                          (b[0] - a[0]) * (c[0] - b[0]) + (b[1] - a[1]) * (c[1] - b[1]))
    return abs(ang - 2 * math.pi) < 1e-6


def _bbox(pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _simplify_outline(ip, holes_um, tol_u, f):
    """Douglas-Peucker to tol_u. Only existing vertices are kept, none is moved, so
    the outline stays on the grid and inside the original (slightly smaller area).
    ip: snapped integer outline (CCW); holes_um: holes in um or None."""
    import shapely
    g = shapely.Polygon(ip, [np.rint(np.asarray(h) * f) for h in holes_um or []])
    if not g.is_valid:
        return ip, holes_um
    g2 = g.simplify(tol_u, preserve_topology=True)
    if g2.is_empty or g2.geom_type != "Polygon":
        return ip, holes_um
    out = _ccw(_clean([(int(round(x)), int(round(y))) for x, y in g2.exterior.coords[:-1]]))
    if len(out) < 3:
        return ip, holes_um
    hs = [np.asarray(r.coords[:-1]) / f for r in g2.interiors]
    return out, (hs or None)


def _merge_convex(tris):
    """Greedy Hertel-Mehlhorn: merge neighbouring convex pieces while convex."""
    polys = {i: list(t) for i, t in enumerate(tris)}
    merged = True
    while merged:
        merged = False
        edge = {}
        for pid, p in polys.items():
            for i in range(len(p)):
                edge[(p[i], p[(i + 1) % len(p)])] = pid
        for (a, b), pid in list(edge.items()):
            qid = edge.get((b, a))
            if qid is None or qid == pid or pid not in polys or qid not in polys:
                continue
            P, Q = polys[pid], polys[qid]
            i = P.index(b)
            if P[i - 1] != a:
                continue
            Pr = P[i:] + P[:i]                 # b ... a
            j = Q.index(a)
            Qr = Q[j:] + Q[:j]                 # a ... b
            if Qr[-1] != b:
                continue
            cand = _clean(Pr + Qr[1:-1])
            if len(cand) >= 3 and _is_convex(cand):
                polys[pid] = cand
                del polys[qid]
                merged = True
                break
    return list(polys.values())


def _reflex_chord_split(geom, min_depth=2.0, reach=8.0, knn=8):
    """Split a merged shape along chords joining its concave corners.

    A union of overlapping convex shapes (merged ellipses) is concave only at
    the points where two outlines cross. Cutting from one crossing point to
    another gives a few large convex pieces whose curved sides are kept intact:
    two overlapping ellipses become two ellipse segments, a cross becomes a
    quadrilateral plus four caps. Returns a list of shapely polygons.
    """
    import shapely
    from shapely.geometry.polygon import orient
    from shapely.ops import polygonize
    geom = orient(geom, 1.0)                 # interior on the left of every ring
    reflex = []                              # (point, angle_out, wedge_angle)
    for ring in [geom.exterior, *geom.interiors]:
        c = _clean([(int(round(x)), int(round(y))) for x, y in ring.coords[:-1]])
        n = len(c)
        if n < 4:
            continue
        for i in range(n):
            v = c[i]
            a, b = c[i - 1], c[(i + 1) % n]
            if (v[0] - a[0]) * (b[1] - v[1]) - (v[1] - a[1]) * (b[0] - v[0]) >= 0:
                continue
            # look a few nm away on both sides so grid-snapping dents are ignored
            k = 1
            while k < 12 and math.hypot(a[0] - v[0], a[1] - v[1]) < reach:
                k += 1
                a = c[(i - k) % n]
            k = 1
            while k < 12 and math.hypot(b[0] - v[0], b[1] - v[1]) < reach:
                k += 1
                b = c[(i + k) % n]
            cr = (v[0] - a[0]) * (b[1] - v[1]) - (v[1] - a[1]) * (b[0] - v[0])
            ab = math.hypot(b[0] - a[0], b[1] - a[1])
            if cr >= 0 or ab == 0 or -cr / ab < min_depth:
                continue
            t0 = math.atan2(b[1] - v[1], b[0] - v[0])
            t1 = math.atan2(a[1] - v[1], a[0] - v[0])
            if reflex and math.hypot(reflex[-1][0][0] - v[0], reflex[-1][0][1] - v[1]) < reach:
                continue                     # same corner seen twice
            reflex.append((v, t0, (t1 - t0) % (2 * math.pi)))
    if len(reflex) < 2:
        return [geom]
    pts = np.array([r[0] for r in reflex], dtype=float)
    cands = set()
    for i in range(len(reflex)):
        d = np.hypot(pts[:, 0] - pts[i, 0], pts[:, 1] - pts[i, 1])
        for j in np.argsort(d)[1:knn + 1]:
            cands.add((float(d[j]), min(i, int(j)), max(i, int(j))))
    inc = defaultdict(list)

    def resolved(i):
        _, t0, th = reflex[i]
        phis = sorted((ang - t0) % (2 * math.pi) for ang in inc[i])
        edges = [0.0] + phis + [th]
        return all(e2 - e1 <= math.pi + 1e-9 for e1, e2 in zip(edges, edges[1:]))

    shapely.prepare(geom)
    chords = []
    cands = sorted(cands)
    k = 0
    while k < len(cands):
        # chords of equal length are decided together, so a symmetric shape
        # gets a symmetric set of cuts
        group = [c for c in cands[k:] if c[0] - cands[k][0] <= 1.5]
        k += len(group)
        for _, i, j in [c for c in group if not (resolved(c[1]) and resolved(c[2]))]:
            line = shapely.LineString([reflex[i][0], reflex[j][0]])
            if not geom.contains(line) or any(line.crosses(c) for c in chords):
                continue
            chords.append(line)
            (xi, yi), (xj, yj) = reflex[i][0], reflex[j][0]
            inc[i].append(math.atan2(yj - yi, xj - xi))
            inc[j].append(math.atan2(yi - yj, xi - xj))
    if not chords:
        return [geom]
    parts = [p for p in polygonize(shapely.unary_union([geom.boundary] + chords))
             if geom.contains(p.representative_point())]
    if len(parts) < 2 or abs(sum(p.area for p in parts) - geom.area) > 1e-6 * geom.area:
        return [geom]
    return parts


def _convex_pieces(geom, hull_tol=1.0, max_vertices=512):
    """Decompose a shapely geometry (integer-ish coords) into convex int polygons."""
    import shapely
    out = []
    if geom.is_empty:
        return out
    if geom.geom_type in ("MultiPolygon", "GeometryCollection"):
        for g in geom.geoms:
            out += _convex_pieces(g, hull_tol, max_vertices)
        return out
    if geom.geom_type != "Polygon":
        return out
    ext = _clean([(int(round(x)), int(round(y))) for x, y in geom.exterior.coords[:-1]])
    if len(ext) < 3:
        return out
    ext = _ccw(ext)
    if not geom.interiors and len(ext) <= max_vertices and _is_convex(ext):
        return [ext]
    # snap to the integer grid, then triangulate and merge
    rings = [ext] + [_clean([(int(round(x)), int(round(y))) for x, y in r.coords[:-1]])
                     for r in geom.interiors]
    rings = [r for r in rings if len(r) >= 3]
    snapped = shapely.Polygon(rings[0], rings[1:])
    if not snapped.is_valid:
        snapped = shapely.make_valid(snapped)
        if snapped.geom_type != "Polygon":
            return _convex_pieces(snapped, hull_tol, max_vertices)
    # Grid snapping leaves sub-LSB dents in curved outlines. If the outline is
    # within hull_tol of its convex hull, write the hull as one shape.
    if not snapped.interiors:
        ch = snapped.convex_hull
        if ch.geom_type == "Polygon" and \
                shapely.hausdorff_distance(snapped.exterior, ch.exterior) <= hull_tol:
            hull = _ccw(_clean([(int(x), int(y)) for x, y in ch.exterior.coords[:-1]]))
            if 3 <= len(hull) <= max_vertices:
                return [hull]
    parts = _reflex_chord_split(snapped)
    if len(parts) > 1:
        for part in parts:
            out += _convex_pieces(part, hull_tol, max_vertices)
        return out
    tris = []
    for t in shapely.constrained_delaunay_triangles(snapped).geoms:
        tp = _ccw(_clean([(int(round(x)), int(round(y))) for x, y in t.exterior.coords[:-1]]))
        if len(tp) == 3 and _area2(tp) != 0:
            tris.append(tp)
    for p in _merge_convex(tris):
        if len(p) > max_vertices:               # very unlikely
            c = p[0]
            out += [[c, p[i], p[i + 1]] for i in range(1, len(p) - 1)]
        else:
            out.append(p)
    return out


# --------------------------------------------------------------------------
# Pattern
# --------------------------------------------------------------------------
class Pattern:
    """A flat list of polygons (um) with a relative dose each."""

    def __init__(self):
        self.shapes = []          # (ndarray Nx2 [um], dose, holes or None)
        self.arrays = []          # dict(cell=Pattern, x0, y0, dx, dy, nx, ny), um

    # ---- geometry input ---------------------------------------------------
    def polygon(self, pts, dose=1.0):
        a = np.asarray(pts, dtype=float)
        if a.ndim != 2 or a.shape[1] != 2 or len(a) < 3:
            raise ValueError("polygon needs an Nx2 array with N >= 3")
        self.shapes.append((a, float(dose), None))
        return self

    def add_array(self, cell, origin=(0.0, 0.0), pitch=(1.0, 1.0), n=(1, 1)):
        """Repeat a unit cell (another Pattern) on a rectangular lattice.

        The unit cell is fractured once and the result reused at every site, so
        identical meta-atoms are cut identically. origin: position of the unit
        cell's (0, 0) at site (0, 0); pitch and origin in um.
        """
        if not cell.shapes:
            raise ValueError("the unit cell is empty")
        if cell.arrays:
            raise ValueError("a unit cell cannot contain arrays")
        dx, dy, nx, ny = float(pitch[0]), float(pitch[1]), int(n[0]), int(n[1])
        if nx < 1 or ny < 1 or (nx > 1 and dx <= 0) or (ny > 1 and dy <= 0):
            raise ValueError("array needs n >= 1 and positive pitches")
        self.arrays.append(dict(cell=cell, x0=float(origin[0]), y0=float(origin[1]),
                                dx=dx, dy=dy, nx=nx, ny=ny))
        return self

    def add_sites(self, cell, xy):
        """Repeat a unit cell (another Pattern) at free positions (N x 2 array, um).

        Like add_array, the unit cell is fractured once and reused, so a metalens
        with a few dozen different meta-atoms stays fast whatever its size.
        """
        xy = np.asarray(xy, dtype=float).reshape(-1, 2)
        if not cell.shapes:
            raise ValueError("the unit cell is empty")
        if cell.arrays:
            raise ValueError("a unit cell cannot contain arrays")
        if len(xy):
            self.arrays.append(dict(cell=cell, sites=xy, x0=0.0, y0=0.0, dx=1.0, dy=1.0, nx=len(xy), ny=1))
        return self

    def add_geometry(self, geom, dose=1.0):
        """Add a shapely Polygon / MultiPolygon (um); holes are kept."""
        if geom.geom_type in ("MultiPolygon", "GeometryCollection"):
            for g in geom.geoms:
                self.add_geometry(g, dose)
        elif geom.geom_type == "Polygon" and not geom.is_empty:
            holes = [np.asarray(r.coords[:-1], dtype=float) for r in geom.interiors]
            self.shapes.append((np.asarray(geom.exterior.coords[:-1], dtype=float),
                                float(dose), holes or None))
        return self

    def merged_ellipses(self, ellipses, dose=1.0, n=None, tol_nm=0.25):
        """Overlapping ellipses fused into one outline, exposed once.

        ellipses: iterable of (cx, cy, a, b, angle_deg), semi-axes in um.
        The fused outline is later cut along the chords joining the points where
        the ellipses cross, so each piece keeps a full curved side.
        """
        import shapely
        tmp = Pattern()
        for cx, cy, a, b, ang in ellipses:
            tmp.ellipse(cx, cy, a, b, ang, 1.0, n, tol_nm)
        return self.add_geometry(
            shapely.union_all([shapely.Polygon(s[0]) for s in tmp.shapes]), dose)

    def merge_overlaps(self):
        """Fuse all shapes of equal dose that touch or overlap (removes double
        exposure). Returns the number of shapes after merging."""
        import shapely
        by_dose = defaultdict(list)
        for ext, dose, holes in self.shapes:
            g = shapely.Polygon(ext, holes)
            by_dose[dose].append(g if g.is_valid else shapely.make_valid(g))
        self.shapes = []
        for dose, geoms in by_dose.items():
            self.add_geometry(shapely.union_all(geoms), dose)
        for a in self.arrays:
            a["cell"].merge_overlaps()
        return self.instances()

    def rect(self, cx, cy, w, h, angle_deg=0.0, dose=1.0):
        """Rectangle centred on (cx, cy)."""
        p = np.array([[-w / 2, -h / 2], [w / 2, -h / 2], [w / 2, h / 2], [-w / 2, h / 2]])
        return self.polygon(self._rot(p, angle_deg) + (cx, cy), dose)

    def ellipse(self, cx, cy, a, b, angle_deg=0.0, dose=1.0, n=None, tol_nm=0.25):
        """Ellipse with semi-axes a, b. n vertices (auto from tol_nm if None)."""
        if n is None:
            r = max(a, b) * 1000.0
            n = int(math.ceil(math.pi / math.acos(max(1 - tol_nm / r, -1)))) if r > tol_nm else 8
            n = int(min(max(n + (-n) % 4, 12), 256))
        t = (np.arange(n) + 0.5) * 2 * math.pi / n
        p = np.column_stack([a * np.cos(t), b * np.sin(t)])
        return self.polygon(self._rot(p, angle_deg) + (cx, cy), dose)

    def circle(self, cx, cy, r, dose=1.0, n=None, tol_nm=0.25):
        return self.ellipse(cx, cy, r, r, 0.0, dose, n, tol_nm)

    def add_gds(self, path, cell=None, doses=None, keep_arrays=True):
        """Add a GDS/OASIS cell.

        doses: {(layer, datatype): relative dose}. None = every layer, dose 1.
        Array references (AREF) without rotation or mirror are kept as arrays, so
        their unit cell is fractured once. Everything else is flattened.
        Returns the number of polygons read (unit-cell polygons counted once).
        """
        import gdstk
        lib = gdstk.read_oas(path) if str(path).lower().endswith(".oas") else gdstk.read_gds(path)
        tops = lib.top_level()
        if cell is None:
            if len(tops) != 1:
                raise ValueError("several top cells, choose one of: "
                                 + ", ".join(c.name for c in tops))
            top = tops[0]
        else:
            top = next((c for c in lib.cells if c.name == cell), None)
            if top is None:
                raise ValueError(f"cell {cell!r} not found")
        scale = lib.unit / 1e-6
        count = [0]

        def dose_of(poly):
            key = (poly.layer, poly.datatype)
            if doses is None:
                return 1.0
            return doses.get(key)

        def add(target, poly, tx=0.0, ty=0.0):
            d = dose_of(poly)
            if d is not None:
                target.polygon((np.asarray(poly.points) + (tx, ty)) * scale, d)
                count[0] += 1

        def walk(c, tx, ty):
            for poly in c.polygons:
                add(self, poly, tx, ty)
            for path_ in c.paths:
                for poly in path_.to_polygons():
                    add(self, poly, tx, ty)
            many = Counter(id(r.cell) for r in c.references if r.repetition.size <= 1) if keep_arrays else {}
            spots = {}
            for ref in c.references:
                sub = ref.cell
                ox, oy = ref.origin
                plain = (isinstance(sub, gdstk.Cell) and not ref.rotation
                         and ref.magnification == 1 and not ref.x_reflection)
                r = ref.repetition
                grid = None
                single = r.size <= 1
                if plain and keep_arrays and not single and r.spacing is not None:
                    grid = (r.spacing[0], r.spacing[1], r.columns, r.rows)
                elif plain and keep_arrays and not single and r.v1 is not None and r.v2 is not None:
                    (ax, ay), (bx, by) = r.v1, r.v2
                    if ay == 0 and bx == 0:
                        grid = (ax, by, r.columns, r.rows)
                    elif ax == 0 and by == 0:
                        grid = (bx, ay, r.rows, r.columns)
                if grid:
                    dx, dy, nx, ny = grid
                    if dx < 0:
                        ox, dx = ox + dx * (nx - 1), -dx
                    if dy < 0:
                        oy, dy = oy + dy * (ny - 1), -dy
                    unit = Pattern()
                    for poly in sub.get_polygons(apply_repetitions=True, include_paths=True):
                        add(unit, poly)
                    if unit.shapes:
                        self.add_array(unit, ((tx + ox) * scale, (ty + oy) * scale),
                                       (dx * scale, dy * scale), (nx, ny))
                elif plain and single and many.get(id(sub), 0) >= 1000 and not sub.references:
                    spots.setdefault(id(sub), (sub, []))[1].append((tx + ox, ty + oy))
                elif plain and single:
                    walk(sub, tx + ox, ty + oy)
                else:
                    for poly in ref.get_polygons(apply_repetitions=True, include_paths=True):
                        add(self, poly, tx, ty)
            for sub, xy in spots.values():
                unit = Pattern()
                for poly in sub.get_polygons(apply_repetitions=True, include_paths=True):
                    add(unit, poly)
                if unit.shapes:
                    self.add_sites(unit, np.array(xy) * scale)

        walk(top, 0.0, 0.0)
        return count[0]

    @staticmethod
    def _rot(p, angle_deg):
        if not angle_deg:
            return p
        c, s = math.cos(math.radians(angle_deg)), math.sin(math.radians(angle_deg))
        return p @ np.array([[c, s], [-s, c]])

    def bbox_um(self):
        boxes = [(*s[0].min(axis=0), *s[0].max(axis=0)) for s in self.shapes]
        for a in self.arrays:
            b = a["cell"].bbox_um()
            if "sites" in a:
                lo, hi = a["sites"].min(axis=0), a["sites"].max(axis=0)
                boxes.append((b[0] + lo[0], b[1] + lo[1], b[2] + hi[0], b[3] + hi[1]))
                continue
            boxes.append((b[0] + a["x0"], b[1] + a["y0"],
                          b[2] + a["x0"] + (a["nx"] - 1) * a["dx"],
                          b[3] + a["y0"] + (a["ny"] - 1) * a["dy"]))
        if not boxes:
            raise ValueError("the pattern is empty")
        b = np.array(boxes, dtype=float)
        return float(b[:, 0].min()), float(b[:, 1].min()), float(b[:, 2].max()), float(b[:, 3].max())

    def instances(self):
        """Number of shapes once arrays are expanded."""
        return len(self.shapes) + sum(len(a["cell"].shapes) * a["nx"] * a["ny"]
                                      for a in self.arrays)

    # ---- fracturing -------------------------------------------------------
    def _layout(self, s: Settings):
        """Extents, field grid. Returns dict in u units."""
        g = s.grid_u
        if s.extent_um is None:
            b = self.bbox_um()
            llx, lly = math.floor(s.u(b[0]) / g) * g, math.floor(s.u(b[1]) / g) * g
            urx, ury = math.ceil(s.u(b[2]) / g) * g, math.ceil(s.u(b[3]) / g) * g
            urx, ury = max(urx, llx + 2 * g), max(ury, lly + 2 * g)
        else:
            llx, lly, urx, ury = (int(round(s.u(v) / g)) * g for v in s.extent_um)
        cx, cy = (llx + urx) // 2, (lly + ury) // 2          # GPF origin
        # Balanced fields: the smallest number of fields that covers the extent,
        # all of equal size and centred on the pattern.
        W, H = urx - llx, ury - lly
        ncols, nrows = math.ceil(W / s.field_u), math.ceil(H / s.field_u)
        if s.balance_fields:
            bx, by = math.ceil(W / ncols / g) * g, math.ceil(H / nrows / g) * g
        else:
            bx = by = s.field_u
        llx, lly = cx - ncols * bx // 2, cy - nrows * by // 2
        return dict(llx=llx, lly=lly, urx=llx + ncols * bx, ury=lly + nrows * by,
                    bx=bx, by=by, ncols=ncols, nrows=nrows, cx=cx, cy=cy)

    @staticmethod
    def _cuts(lo, hi, origin, block, sfs):
        """Cut positions between lo and hi: field borders + sub-field grid."""
        cuts = {lo, hi}
        k = (lo - origin) // block
        while origin + k * block < hi:
            f0 = origin + k * block
            j = max(0, (lo - f0) // sfs)
            while f0 + j * sfs < min(hi, f0 + block):
                if f0 + j * sfs > lo:
                    cuts.add(f0 + j * sfs)
                j += 1
            k += 1
        return sorted(cuts)

    def fracture(self, s: Settings):
        """Return (pieces, layout). piece = (int CCW convex pts, dose)."""
        import shapely
        s.validate()
        L = self._layout(s)
        pieces, stats = [], Counter()
        f = 1000.0 / s.sfr_nm
        # Main-deflection pitch. Shapes are assigned to a cell by their lower-left
        # corner, so the pitch is the sub-field size minus the largest small shape:
        # every small shape (meta-atom) then fits whole inside one deflection range.
        small_max = 0
        unit_shapes = [sh for a in self.arrays for sh in a["cell"].shapes]
        for pts_um, _, _ in self.shapes + unit_shapes:
            d = int(math.ceil((pts_um.max(axis=0) - pts_um.min(axis=0)).max() * f)) + 1
            if d <= s.sfs_u // 4:
                small_max = max(small_max, d)
        q = s.bss_u * s.mr // math.gcd(s.bss_u, s.mr)
        pitch = L["pitch"] = (s.sfs_u - small_max) // q * q
        tol = s.convex_tol_nm / s.sfr_nm
        cache = {}
        simp = s.simplify_nm / s.sfr_nm
        simp_cache = {}

        def snap(arr):
            return _clean([tuple(v) for v in np.rint(arr * f).astype(np.int64).tolist()])

        def thin_out(c):
            """Drop grid cuts closer than one beam step to a neighbour, so no slice
            narrower than a beam step is created (the piece grows by < 1 step)."""
            out = [c[0]]
            for v in c[1:-1]:
                if v - out[-1] >= s.bss_u and c[-1] - v >= s.bss_u:
                    out.append(v)
            out.append(c[-1])
            return out

        def grid_cut(geom, x0, y0, x1, y1):
            parts = []
            xc = thin_out(self._cuts(x0, x1, L["llx"], L["bx"], pitch))
            yc = thin_out(self._cuts(y0, y1, L["lly"], L["by"], pitch))
            shapely.prepare(geom)
            for i in range(len(xc) - 1):
                for j in range(len(yc) - 1):
                    cell = shapely.box(xc[i], yc[j], xc[i + 1], yc[j + 1])
                    if geom.contains(cell):
                        parts.append([(xc[i], yc[j]), (xc[i + 1], yc[j]),
                                      (xc[i + 1], yc[j + 1]), (xc[i], yc[j + 1])])
                    elif geom.intersects(cell):
                        parts += _convex_pieces(geom.intersection(cell), tol)
            return parts

        for pts_um, dose, holes in self.shapes:
            if dose <= 0.5:
                raise ValueError("relative dose must be > 0.5 (clock would overflow); "
                                 "lower the base dose in the job and rescale")
            ip = snap(pts_um)
            if len(ip) < 3 or _area2(ip) == 0:
                stats["degenerate_dropped"] += 1
                continue
            ip = _ccw(ip)
            if simp > 0 and len(ip) > 8:
                if holes:
                    ip, holes = _simplify_outline(ip, holes, simp, f)
                else:                       # identical outlines are simplified once
                    ox, oy = ip[0]
                    k = tuple((x - ox, y - oy) for x, y in ip)
                    if k not in simp_cache:
                        simp_cache[k] = _simplify_outline(list(k), None, simp, f)[0]
                    ip = [(x + ox, y + oy) for x, y in simp_cache[k]]
            x0, y0, x1, y1 = _bbox(ip)
            if x0 < L["llx"] or y0 < L["lly"] or x1 > L["urx"] or y1 > L["ury"]:
                raise ValueError("shape outside extent_um")
            small = (x1 - x0) <= pitch and (y1 - y0) <= pitch
            convex = not holes and len(ip) <= 512 and _is_convex(ip)
            if small and convex:
                pieces.append((ip, dose))
                stats["whole"] += 1
                continue
            hs = [h for h in (snap(h) for h in holes or []) if len(h) >= 3]
            geom = shapely.Polygon(ip, hs)
            if not geom.is_valid:
                geom = shapely.make_valid(geom)
            if convex or (not small and len(ip) + sum(map(len, hs)) > 3000):
                parts = grid_cut(geom, x0, y0, x1, y1)     # plain large shape
                stats["cut_on_subfield_grid"] += 1
            else:
                # concave: split into convex pieces first (chords between concave
                # corners), then cut only the pieces that exceed the sub-field
                parts = []
                # identical shapes (same outline up to a translation) are split once
                key = (tuple((x - x0, y - y0) for x, y in ip),
                       tuple(tuple((x - x0, y - y0) for x, y in h) for h in hs))
                rel = cache.get(key)
                if rel is None:
                    rel = cache[key] = [[(x - x0, y - y0) for x, y in c]
                                        for c in _convex_pieces(geom, tol)]
                else:
                    stats["reused_from_cache"] += 1
                conv = [[(x + x0, y + y0) for x, y in c] for c in rel]
                stats["concave_split"] += len(conv) > 1
                for c in conv:
                    # drop only crumbs: a piece smaller than half a shot. A thin but long
                    # piece is part of the shape (a ring, say) and removing it leaves a gap.
                    if abs(_area2(c)) / 2 < 0.5 * s.bss_u * s.bss_u:
                        stats["slivers_dropped"] += 1
                        continue
                    cx0, cy0, cx1, cy1 = _bbox(c)
                    if (cx1 - cx0) <= pitch and (cy1 - cy0) <= pitch:
                        parts.append(c)
                    else:
                        parts += grid_cut(shapely.Polygon(c), cx0, cy0, cx1, cy1)
            for p in parts:
                bx0, by0, bx1, by1 = _bbox(p)
                if bx1 > bx0 and by1 > by0:
                    pieces.append((p, dose))
        for p, _ in pieces:
            bx0, by0, bx1, by1 = _bbox(p)
            if min(bx1 - bx0, by1 - by0) < s.bss_u:
                stats["slivers_below_bss"] += 1
        stats["pieces"] = len(pieces)
        if not self.shapes:
            L["stats"] = stats
            return pieces, L
        L["stats"] = stats
        return pieces, L

    def _fracture_arrays(self, s: Settings, pieces, stats, L):
        """Fracture each unit cell once. Returns the arrays that are written as
        arrays; the others are expanded into pieces (slow reference path)."""
        import dataclasses
        out = []
        sub = dataclasses.replace(s, extent_um=None, pec_beta_um=None)
        done = {}                                  # unit cells shared by several arrays
        for a in self.arrays:
            if id(a["cell"]) not in done:
                done[id(a["cell"])] = a["cell"].fracture(sub)[0]
                stats["array_unit_cells"] += 1
                stats["unit_pieces_unique"] += len(done[id(a["cell"])])
            unit = done[id(a["cell"])]
            nx, ny = a["nx"], a["ny"]
            xf, yf, dxf, dyf = s.u(a["x0"]), s.u(a["y0"]), s.u(a["dx"]), s.u(a["dy"])
            dx, dy = int(round(dxf)), int(round(dyf))
            on_grid = ((nx == 1 or (dx % s.mr == 0 and abs(dxf - dx) < 1e-6))
                       and (ny == 1 or (dy % s.mr == 0 and abs(dyf - dy) < 1e-6)))
            stats["array_instances"] += nx * ny * len(a["cell"].shapes)
            stats["array_unit_pieces"] += len(unit)
            room = s.maxdef_u - L["pitch"]            # largest piece a sub-field cell can host
            fits = all(max(b[2] - b[0], b[3] - b[1]) <= room
                       for b in (_bbox(p) for p, _ in unit))
            bxs = [_bbox(p) for p, _ in unit]
            rec = dict(unit=unit, xf=xf, yf=yf, dxf=dxf, dyf=dyf, nx=nx, ny=ny,
                       ox=int(round(xf)), oy=int(round(yf)), dx=dx, dy=dy,
                       ubx=(min(b[0] for b in bxs), max(b[0] for b in bxs)),
                       uby=(min(b[1] for b in bxs), max(b[1] for b in bxs)))
            if "sites" in a:                          # free positions, in u
                rec["sx"] = np.rint(a["sites"][:, 0] * s.u(1.0)).astype(np.int64)
                rec["sy"] = np.rint(a["sites"][:, 1] * s.u(1.0)).astype(np.int64)
                on_grid = False
            if s.array_mode == "repeat" and on_grid:
                out.append(dict(rec, mode="repeat"))
                continue
            if s.array_mode in ("subfield", "repeat") and fits:
                out.append(dict(rec, mode="subfield"))
                continue
            if nx * ny * len(unit) > 3_000_000:
                raise ValueError("array too large for the instance-by-instance reference path")
            stats["arrays_expanded"] += 1
            if "sites" in a:
                for tx, ty in zip(rec["sx"].tolist(), rec["sy"].tolist()):
                    pieces += [([(x + tx, y + ty) for x, y in p], d) for p, d in unit]
                continue
            for j in range(ny):
                ty = int(round(yf + j * dyf))
                for i in range(nx):
                    tx = int(round(xf + i * dxf))
                    pieces += [([(x + tx, y + ty) for x, y in p], d) for p, d in unit]
        return out

    # ---- writing ----------------------------------------------------------
    def write_gpf(self, path, settings: Settings | None = None):
        s = settings or Settings()
        if s.pec_beta_um and self.arrays and s.array_mode != "explicit":
            raise ValueError(
                "PEC gives each instance its own dose, which arrays do not carry yet. "
                "Use array_mode='explicit' (small arrays) or switch PEC off.")
        pieces, L = self.fracture(s)
        arrays = self._fracture_arrays(s, pieces, L["stats"], L)
        L["stats"]["pieces"] = len(pieces)
        if not pieces and not arrays:
            raise ValueError("nothing to write")
        pec = {}
        if s.pec_beta_um:
            pieces, pec = proximity_correction(pieces, s)
        doses = sorted({d for _, d in pieces} | {d for a in arrays for _, d in a["unit"]})
        name = (s.name or str(path).replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0])
        name_b = name.encode("ascii", "replace")
        # blocks between the user header and the data, laid out as BEAMER does:
        # the table of clock values (only with several doses), then the layout name
        pre = b""
        if len(doses) > 1:
            table = b"".join(struct.pack(">I", _clock(d)) for d in doses)
            pre += table.ljust(-(-len(table) // 512) * 512, b"\0")
        pre += name_b.ljust(-(-(len(name_b) + 1) // 512) * 512, b"\0")
        data_start = HEADER_SIZE + USER_HEADER_SIZE + len(pre)
        acc = dict(pix=0.0, floating=0, groups=0, array_groups=0, written=0)
        index, largest, pos = [], 0, data_start
        with open(path, "wb") as fh:
            fh.write(b"\0" * data_start)
            for off_x, off_y, le in _encode_fields(pieces, L, s, arrays, acc):
                if s.compress:
                    enc, lg = _zip_field(le)
                    largest = max(largest, lg)
                else:
                    enc = np.frombuffer(le, dtype="<u4").byteswap().tobytes()
                fh.write(enc)
                index.append((off_x, off_y, pos, pos + len(enc)))
                pos += len(enc)
            index_offset = pos
            for off_x, off_y, start, end in index:
                fh.write(struct.pack(_INDEX_FMT, off_x, off_y, 0.0, start, end, 0))
            file_size = index_offset + _INDEX_SIZE * len(index)
            mfr_um = s.main_lsb_nm / 1000.0
            sfr_um = s.sfr_nm / 1000.0
            hv = dict(
                Title=TITLE, Version=s.version.encode("ascii"),
                MainFieldResolutionX=mfr_um, MainFieldResolutionY=mfr_um,
                SubFieldResolutionX=sfr_um, SubFieldResolutionY=sfr_um,
                ResolutionX=s.resolution, ResolutionY=s.resolution,
                BeamStepSizeX=s.bss_u, BeamStepSizeY=s.bss_u,
                PatternSizeX=-(-(L["urx"] - L["llx"]) // (s.mr * s.resolution)),
                PatternSizeY=-(-(L["ury"] - L["lly"]) // (s.mr * s.resolution)),
                MainFieldSizeX=L["bx"] // (s.mr * s.resolution),
                MainFieldSizeY=L["by"] // (s.mr * s.resolution),
                SubFieldSizeX=s.sfs_u, SubFieldSizeY=s.sfs_u,
                HighTension=s.voltage_kv * 1000000,
                ShapeTypes=s.shape_types,
                SubFieldPlacement=SUBFIELD_PLACEMENT_LOWERLEFT,
                NrMainFields=len(index),
                MainFieldPlacement=MAINFIELD_PLACEMENT_FLOATING,
                FractureStyle=FRACTURE_STYLE,
                NrMainFieldBits=MAIN_BITS, NrSubFieldBits=SUB_BITS, WorkLevel=1,
                MinFreqFactor=_clock(max(doses)), MaxFreqFactor=_clock(min(doses)),
                NrFreqFactors=len(doses),
                PixelTime=int(round(acc["pix"])), FileSize=file_size,
                HeaderOffset=HEADER_SIZE, IndexOffset=index_offset,
                StructureOffset=0, SequenceSize=0, MarkerOffset=0,
                StructureSize=0, MarkerSize=0,
                RefFreqFactor=0, LargestZipBlockSize=largest, DoseMappingOffset=0,
            )
            hdr = struct.pack(_HDR_FMT, *[hv[k] for k in _HDR_NAMES]).ljust(HEADER_SIZE, b"\0")
            now = datetime.datetime.now()
            tail = f"PATTERN SUBFIELD COUNT - {acc['groups']}\n"
            if len(doses) > 1:
                tail += f"PATTERN FREQUENCIES - {len(doses)}\n"
            tail += f"CONTRIB_LAYOUTS_NUM_AND_SIZE = 1 {len(name_b) + 1}\n"
            user = struct.pack(
                _USER_FMT, name_b[:79],
                f"{now.day}-{now.month}-{now.year}".encode(), now.strftime("%H:%M").encode(),
                b"gpfgen", __version__.encode(), s.source_format.encode()[:47],
            ) + tail.encode()
            fh.seek(0)
            fh.write(hdr)
            fh.write(user.ljust(USER_HEADER_SIZE, b"\0"))
            fh.write(pre)
        return dict(
            path=str(path), file_size=file_size, fields=len(index),
            field_grid=(L["ncols"], L["nrows"]),
            field_size_um=(s.um(L["bx"]), s.um(L["by"])),
            extent_um=tuple(s.um(L[k]) for k in ("llx", "lly", "urx", "ury")),
            origin_um=(s.um(L["cx"]), s.um(L["cy"])),
            shapes_in=self.instances(), doses=doses,
            array_groups=acc["array_groups"], main_deflections=acc["groups"],
            shapes_written=acc["written"], uncompressed_mb=acc.get("bytes", 0) / 1e6,
            deflection_pitch_um=s.um(L["pitch"]),
            floating_deflections=acc["floating"], **dict(L["stats"]), **pec,
        )


def _record_safe_cuts(words, step):
    """Block boundaries at most `step` records apart that never fall inside a
    polygon's vertex list. cjob reads every block on its own, so a polygon split
    across two blocks desynchronises it (seen as MZ_DATA_ERROR on the EBPG).
    Vertex words cannot be mistaken for a polygon header: their top byte is the
    upper half of a 14-bit sub-field coordinate, at most 0x3F, below 0x4D."""
    n = len(words)
    if n <= step:
        return [0, n]
    heads = np.flatnonzero((words >> 24) == IC_POLYGON)
    ends = heads + 1 + (words[heads] & 0xFFFF).astype(np.int64)
    cuts, c = [0], 0
    while n - c > step:
        t = c + step
        i = np.searchsorted(heads, t, side="left") - 1      # last header before t
        if i >= 0 and ends[i] > t:
            t = int(heads[i])                               # cut just before that polygon
        if t <= c:
            raise RuntimeError("a single polygon record is larger than a block")
        cuts.append(t)
        c = t
    cuts.append(n)
    return cuts


def _zip_field(le_bytes, level=6):
    """Split the records of a field into zlib blocks, laid out as in BEAMER files:
    [0x90 | number of records][compressed length][compressed bytes, padded to 4],
    with every 4-byte group stored byte-reversed like the plain records.
    Blocks end on record boundaries, as BEAMER's do."""
    words = np.frombuffer(le_bytes, dtype="<u4")
    cuts = _record_safe_cuts(words, ZIP_BLOCK_WORDS)
    out, largest = [], 0
    for a, b in zip(cuts[:-1], cuts[1:]):
        chunk = words[a:b].tobytes()
        comp = zlib.compress(chunk, level)
        clen = len(comp)
        comp += b"\0" * (-clen % 4)
        out.append(struct.pack(">II", (IC_ZIP << 24) | (b - a), clen))
        out.append(np.frombuffer(comp, dtype="<u4").byteswap().tobytes())
        largest = max(largest, len(chunk))
    return b"".join(out), largest


def _iter_blocks(raw, start, end):
    """Yield the records of one field as lists of ints, block by block.
    Handles plain (byte-reversed) records and zlib blocks."""
    pos = start
    while pos + 4 <= end:
        w0 = struct.unpack(">I", raw[pos:pos + 4])[0]
        if w0 >> 24 == IC_ZIP and pos + 8 <= end:
            clen = struct.unpack(">I", raw[pos + 4:pos + 8])[0]
            pad = (clen + 3) // 4 * 4
            comp = np.frombuffer(raw[pos + 8:pos + 8 + pad], dtype="<u4").byteswap().tobytes()
            yield np.frombuffer(zlib.decompress(comp), dtype="<u4").tolist()
            pos += 8 + pad
        else:
            yield np.frombuffer(raw[pos:end], dtype=">u4").tolist()
            return


def proximity_correction(pieces, s: Settings):
    """Dose-modulation PEC with a double-Gaussian point spread function.

    Each piece gets the dose that makes the energy at its edge equal to that of
    the reference density at dose 1:
        d * f + eta * B = (1/2 + eta * rho_ref) * u
    f = erf(w / alpha) / 2 is the forward share at the edge of a feature of width
    w, B is the dose-weighted pattern density convolved with the backscatter
    Gaussian exp(-r^2/beta^2) / (pi beta^2), and u is the dose asked by the user.
    Long range only: one dose per piece, nothing is cut inside a shape.
    Returns (pieces with new doses, report).
    """
    beta, eta = float(s.pec_beta_um), float(s.pec_eta)
    if beta <= 0 or eta < 0:
        raise ValueError("pec_beta_um must be > 0 and pec_eta >= 0")
    n = len(pieces)
    area, cx, cy, wid, u = (np.zeros(n) for _ in range(5))
    k_um = s.sfr_nm / 1000.0
    for i, (pts, dose) in enumerate(pieces):
        a = np.asarray(pts, dtype=float) * k_um
        b = np.roll(a, -1, axis=0)
        area[i] = abs(np.sum(a[:, 0] * b[:, 1] - b[:, 0] * a[:, 1])) / 2
        per = np.sum(np.hypot(*(b - a).T))
        wid[i] = 2 * area[i] / per if per else 0.0
        cx[i], cy[i] = (a[:, 0].min() + a[:, 0].max()) / 2, (a[:, 1].min() + a[:, 1].max()) / 2
        u[i] = dose
    from math import erf
    alpha_um = max(s.pec_alpha_nm, 1e-6) / 1000.0
    f = 0.5 * np.array([erf(w / alpha_um) for w in wid])
    f = np.maximum(f, 0.05)
    # density grid, padded so the periodic FFT does not wrap energy around
    pad = 4 * beta
    x0, y0 = cx.min() - pad, cy.min() - pad
    W, H = cx.max() - cx.min() + 2 * pad, cy.max() - cy.min() + 2 * pad
    p = max(beta / 8, max(W, H) / 3000)
    nx, ny = int(math.ceil(W / p)) + 2, int(math.ceil(H / p)) + 2
    gx, gy = (cx - x0) / p, (cy - y0) / p
    ix, iy = np.floor(gx).astype(int), np.floor(gy).astype(int)
    tx, ty = gx - ix, gy - iy
    fx = np.fft.rfftfreq(nx, p)[None, :]
    fy = np.fft.fftfreq(ny, p)[:, None]
    kernel = np.exp(-(math.pi * beta) ** 2 * (fx ** 2 + fy ** 2))

    def backscatter(weight):
        g = np.zeros((ny, nx))
        np.add.at(g, (iy, ix), weight * (1 - tx) * (1 - ty))
        np.add.at(g, (iy, ix + 1), weight * tx * (1 - ty))
        np.add.at(g, (iy + 1, ix), weight * (1 - tx) * ty)
        np.add.at(g, (iy + 1, ix + 1), weight * tx * ty)
        c = np.fft.irfft2(np.fft.rfft2(g / (p * p)) * kernel, s=(ny, nx))
        return (c[iy, ix] * (1 - tx) * (1 - ty) + c[iy, ix + 1] * tx * (1 - ty)
                + c[iy + 1, ix] * (1 - tx) * ty + c[iy + 1, ix + 1] * tx * ty)

    ref = 1.0 if s.pec_ref_density is None else s.pec_ref_density
    target = (0.5 + eta * ref) * u
    spread = lambda e: float((e.max() - e.min()) / e.mean() * 50)     # +/- percent
    b_before = backscatter(area * u)
    before = spread((f * u + eta * b_before) / u)
    d = u.copy()
    it = 0
    for it in range(1, 61):
        new = d * target / (f * d + eta * backscatter(area * d))
        change = float(np.max(np.abs(new / d - 1)))
        d = new
        if change < 5e-4:
            break
    if s.pec_ref_density is None:
        d = d / np.min(d / u)
    if s.pec_dose_step > 0:
        q = math.log1p(s.pec_dose_step)
        d = np.exp(np.round(np.log(d) / q) * q)
    after = spread((f * d + eta * backscatter(area * d)) / u)
    if d.min() <= 0.5:
        raise ValueError("PEC gives a relative dose below 0.5; raise pec_ref_density or the input doses")
    out = [(pts, float(round(dv, 6))) for (pts, _), dv in zip(pieces, d)]
    density = b_before / np.maximum(u, 1e-9)
    return out, dict(pec_iterations=it, pec_dose_min=float(d.min()), pec_dose_max=float(d.max()),
                     pec_edge_energy_spread_before_pct=before,
                     pec_edge_energy_spread_after_pct=after,
                     pec_density_min=float(density.min()), pec_density_max=float(density.max()),
                     pec_grid_um=p)


def _clock(dose):
    return int(math.floor(2147483648.0 / dose))


def _array_field_words(arrays, L, s, row, col, acc):
    """Records of all array instances whose lower-left corner lies in one field,
    grouped by sub-field cell. Built with numpy: millions of instances per second."""
    P, mr = L["pitch"], s.mr
    fx, fy = L["llx"] + col * L["bx"], L["lly"] + row * L["by"]
    first_col, last_col = col == 0, col == L["ncols"] - 1
    first_row, last_row = row == 0, row == L["nrows"] - 1
    Xs, Ys, Ks, table = [], [], [], []
    for a in arrays:
        if "sx" in a:                                              # free positions
            for pts, dose in a["unit"]:
                bx0, by0, _, _ = _bbox(pts)
                xs, ys = a["sx"] + bx0 - fx, a["sy"] + by0 - fy
                m = ((xs >= 0) | first_col) & ((xs < L["bx"]) | last_col)
                m &= ((ys >= 0) | first_row) & ((ys < L["by"]) | last_row)
                kid = len(table)
                ring = list(pts) + ([pts[0]] if s.close_polygons else [])
                table.append((np.array([((y - by0) & 0xFFFF) << 16 | ((x - bx0) & 0xFFFF) for x, y in ring],
                                       dtype=np.int64), _clock(dose), _area2(pts) / 2.0 * dose))
                if m.any():
                    Xs.append(xs[m]); Ys.append(ys[m])
                    Ks.append(np.full(int(m.sum()), kid, dtype=np.int64))
            continue
        # skip arrays that cannot have a corner in this field (cheap bounding test)
        ux0, ux1 = a["ubx"]
        uy0, uy1 = a["uby"]
        x_lo, x_hi = a["xf"] + min(0, (a["nx"] - 1) * a["dxf"]) + ux0, a["xf"] + max(0, (a["nx"] - 1) * a["dxf"]) + ux1
        y_lo, y_hi = a["yf"] + min(0, (a["ny"] - 1) * a["dyf"]) + uy0, a["yf"] + max(0, (a["ny"] - 1) * a["dyf"]) + uy1
        if (not first_col and x_hi < fx - 1) or (not last_col and x_lo >= fx + L["bx"] + 1) or \
           (not first_row and y_hi < fy - 1) or (not last_row and y_lo >= fy + L["by"] + 1):
            continue
        ii, jj = np.arange(a["nx"]), np.arange(a["ny"])
        sx = np.rint(a["xf"] + ii * a["dxf"]).astype(np.int64)     # site positions, u
        sy = np.rint(a["yf"] + jj * a["dyf"]).astype(np.int64)
        for pts, dose in a["unit"]:
            bx0, by0, _, _ = _bbox(pts)
            xs, ys = sx + bx0 - fx, sy + by0 - fy                  # piece LL rel. to field LL
            mx = (xs >= 0) | first_col
            mx &= (xs < L["bx"]) | last_col
            my = (ys >= 0) | first_row
            my &= (ys < L["by"]) | last_row
            xs, ys = xs[mx], ys[my]
            kid = len(table)
            ring = list(pts) + ([pts[0]] if s.close_polygons else [])
            cw = np.array([((y - by0) & 0xFFFF) << 16 | ((x - bx0) & 0xFFFF) for x, y in ring],
                          dtype=np.int64)
            table.append((cw, _clock(dose), _area2(pts) / 2.0 * dose))
            if len(xs) and len(ys):
                XX, YY = np.meshgrid(xs, ys)
                Xs.append(XX.ravel()); Ys.append(YY.ravel())
                Ks.append(np.full(XX.size, kid, dtype=np.int64))
    if not Xs:
        return None
    X, Y, K = np.concatenate(Xs), np.concatenate(Ys), np.concatenate(Ks)
    X, Y = np.clip(X, 0, L["bx"] - 1), np.clip(Y, 0, L["by"] - 1)
    cc, cr = X // P, Y // P
    ncc = L["bx"] // P + 2
    ser = np.where(cr % 2 == 0, cc, ncc - 1 - cc)                  # serpentine over cells
    order = np.argsort(((cr * ncc + ser) << 42) | (Y << 21) | X, kind="stable")
    X, Y, K, cc, cr = X[order], Y[order], K[order], cc[order], cr[order]
    cell = cr * ncc + cc
    first = np.r_[True, cell[1:] != cell[:-1]]
    clocks = np.array([t[1] for t in table], dtype=np.int64)[K]
    chg = np.r_[True, clocks[1:] != clocks[:-1]]
    nk = np.array([len(t[0]) for t in table], dtype=np.int64)[K]
    length = nk + 4 + 2 * first + 3 * chg
    p = np.cumsum(length) - length
    out = np.empty(int(length.sum()), dtype="<u4")
    pm = p[chg]
    out[pm] = (IC_FREQ_LSW << 24) | (clocks[chg] & 0xFFFF)
    out[pm + 1] = (IC_FREQ_MSW << 24) | (clocks[chg] >> 16)
    out[pm + 2] = (IC_MSF << 24) | s.bss_u
    p = p + 3 * chg
    pm = p[first]
    out[pm] = (IC_MAIN_X << 24) | (MAIN_MID + (cc[first] * P - L["bx"] // 2) // mr)
    out[pm + 1] = (IC_MAIN_Y << 24) | (MAIN_MID + (cr[first] * P - L["by"] // 2) // mr)
    p = p + 2 * first
    out[p] = (IC_OFFSET_X << 24) | (X - cc * P)
    out[p + 1] = (IC_OFFSET_Y << 24) | (Y - cr * P)
    out[p + 2] = (IC_POLYGON << 24) | (POLYGON_CLEAR << 16) | nk
    act_poly = (IC_ACTIVATE << 24) | (SHAPE_POLYGON << 19) | ACT_POLY_OUTLINE
    for kid, (cw, _, area_dose) in enumerate(table):
        ps = p[K == kid] + 3
        if not len(ps):
            continue
        for v in range(len(cw)):
            out[ps + v] = cw[v]
        out[ps + len(cw)] = act_poly
        acc["pix"] += area_dose / (s.bss_u * s.bss_u) * len(ps)
    acc["groups"] += int(first.sum())
    acc["written"] += len(K)
    return out


def _encode_fields(pieces, L, s: Settings, arrays, acc):
    """Sort pieces into fields / sub-fields. Yields (offset_x_um, offset_y_um,
    little-endian record bytes) for each field, in writing order."""
    pack = struct.Struct("<I").pack
    mr = s.mr
    fields = defaultdict(list)
    afields = defaultdict(list)
    P = L["pitch"]
    cells = defaultdict(list)
    for pts, dose in pieces:
        x0, y0, x1, y1 = _bbox(pts)
        col = min((x0 - L["llx"]) // L["bx"], L["ncols"] - 1)
        row = min((y0 - L["lly"]) // L["by"], L["nrows"] - 1)
        fcx = L["llx"] + col * L["bx"] + L["bx"] // 2      # field centre, u
        fcy = L["lly"] + row * L["by"] + L["by"] // 2
        sc = (x0 - (fcx - L["bx"] // 2)) // P
        sr = (y0 - (fcy - L["by"] // 2)) // P
        # coordinates relative to the field centre from here on
        cells[(row, col, sr, sc)].append((y0 - fcy, x0 - fcx, x1 - fcx, y1 - fcy,
                                          [(x - x0, y - y0) for x, y in pts], dose))
        acc["pix"] += _area2(pts) / 2.0 / (s.bss_u * s.bss_u) * dose
    for (row, col, sr, sc), items in cells.items():
        mx = -(L["bx"] // 2) + sc * P                       # cell LL rel. to field centre
        my = -(L["by"] // 2) + sr * P
        groups = [[mx, my, []]]
        overflow = []
        for it in sorted(items):
            (groups[0][2] if it[2] - mx <= s.maxdef_u and it[3] - my <= s.maxdef_u
             else overflow).append(it)
        # shapes sticking out of the deflection range share floating origins
        while overflow:
            gx = min(it[1] for it in overflow)
            gy = min(it[0] for it in overflow)
            gx, gy = gx - gx % mr, gy - gy % mr
            inside = [it for it in overflow
                      if it[2] - gx <= s.maxdef_u and it[3] - gy <= s.maxdef_u]
            if not inside:                                   # origin at one shape's own LL
                it = overflow[0]
                gx, gy = it[1] - it[1] % mr, it[0] - it[0] % mr
                inside = [it]
                if it[2] - gx > s.maxdef_u or it[3] - gy > s.maxdef_u:
                    raise RuntimeError("internal: piece larger than the sub-field")
            groups.append([gx, gy, inside])
            ids = {id(it) for it in inside}
            overflow = [it for it in overflow if id(it) not in ids]
            acc["floating"] += 1
        for gi, (gx, gy, members) in enumerate(groups):
            main_x, main_y = MAIN_MID + gx // mr, MAIN_MID + gy // mr
            if not (0 <= main_x < (1 << MAIN_BITS) and 0 <= main_y < (1 << MAIN_BITS)):
                raise RuntimeError("main deflection out of DAC range")
            for y0, x0, _, _, rel, dose in members:
                fields[(row, col)].append((sr, sc, gi, y0, x0, main_x, main_y,
                                           x0 - gx, y0 - gy, rel, dose))

    # Arrays in "repeat" mode: one record group per unit piece and per field.
    def span(lo_edge, hi_edge, p0, step, n, first, last):
        step = max(step, 1)
        lo = 0 if first else max(0, -((p0 - lo_edge) // step))
        hi = n - 1 if last else min(n - 1, -((p0 - hi_edge) // step) - 1)
        return lo, hi

    rep_arrays = [a for a in arrays if a["mode"] == "repeat"]
    sub_arrays = [a for a in arrays if a["mode"] == "subfield"]
    for a in rep_arrays:
        for pts, dose in a["unit"]:
            bx0, by0, bx1, by1 = _bbox(pts)
            px, py = bx0 + a["ox"], by0 + a["oy"]
            rel = [(x - bx0, y - by0) for x, y in pts]
            for col in range(L["ncols"]):
                fx = L["llx"] + col * L["bx"]
                i0, i1 = span(fx, fx + L["bx"], px, a["dx"], a["nx"], col == 0, col == L["ncols"] - 1)
                if i1 < i0:
                    continue
                for row in range(L["nrows"]):
                    fy = L["lly"] + row * L["by"]
                    j0, j1 = span(fy, fy + L["by"], py, a["dy"], a["ny"], row == 0, row == L["nrows"] - 1)
                    if j1 < j0:
                        continue
                    X = px + i0 * a["dx"] - (fx + L["bx"] // 2)
                    Y = py + j0 * a["dy"] - (fy + L["by"] // 2)
                    ni, nj = i1 - i0 + 1, j1 - j0 + 1
                    main_x, main_y = MAIN_MID + (X - X % mr) // mr, MAIN_MID + (Y - Y % mr) // mr
                    far_x = main_x + (ni - 1) * a["dx"] // mr
                    far_y = main_y + (nj - 1) * a["dy"] // mr
                    if min(main_x, main_y) < 0 or max(far_x, far_y) >= (1 << MAIN_BITS):
                        raise RuntimeError("array deflection out of DAC range")
                    afields[(row, col)].append((main_x, main_y, X % mr, Y % mr, rel, dose,
                                                a["dx"] // mr, ni, a["dy"] // mr, nj))
                    acc["pix"] += _area2(pts) / 2.0 / (s.bss_u * s.bss_u) * dose * ni * nj

    all_doses = [d for _, d in pieces] + [d for a in arrays for _, d in a["unit"]]
    nominal = _clock(min(all_doses))               # lowest dose = highest clock
    act_poly = (IC_ACTIVATE << 24) | (SHAPE_POLYGON << 19) | ACT_POLY_OUTLINE
    keys = set(fields) | set(afields)
    if sub_arrays:
        keys |= {(r, c) for r in range(L["nrows"]) for c in range(L["ncols"])}
    n = 0
    for row, col in sorted(keys, key=lambda rc: (rc[0], rc[1] if rc[0] % 2 == 0 else -rc[1])):
        vec = _array_field_words(sub_arrays, L, s, row, col, acc) if sub_arrays else None
        if vec is None and (row, col) not in fields and (row, col) not in afields:
            continue
        n += 1
        buf = bytearray()
        fcx = L["llx"] + col * L["bx"] + L["bx"] // 2
        fcy = L["lly"] + row * L["by"] + L["by"] // 2
        # field preamble, same record order as the reference converter
        buf += pack((IC_MOVESTAGE << 24) | n)
        for ic in (IC_MAIN_X, IC_MAIN_Y, IC_OFFSET_X, IC_OFFSET_Y):
            buf += pack(ic << 24)
        buf += pack((IC_FREQ_MSW << 24) | (nominal >> 16))
        buf += pack((IC_FREQ_LSW << 24) | (nominal & 0xFFFF))
        buf += pack((IC_MSF << 24) | s.bss_u)
        items = sorted(fields.get((row, col), ()),
                       key=lambda t: (t[0], t[1] if t[0] % 2 == 0 else -t[1], t[2], t[3], t[4]))
        prev_sub = prev_main = prev_clock = None
        for sr, sc, gi, _, _, main_x, main_y, ox, oy, rel, dose in items:
            new_sub = (sr, sc, gi) != prev_sub
            prev_sub = (sr, sc, gi)
            clock = _clock(dose)
            if new_sub or clock != prev_clock:
                buf += pack((IC_FREQ_LSW << 24) | (clock & 0xFFFF))
                buf += pack((IC_FREQ_MSW << 24) | (clock >> 16))
                buf += pack((IC_MSF << 24) | s.bss_u)
                prev_clock = clock
            if new_sub or (main_x, main_y) != prev_main:
                buf += pack((IC_MAIN_X << 24) | main_x)
                buf += pack((IC_MAIN_Y << 24) | main_y)
                prev_main = (main_x, main_y)
                acc["groups"] += 1
            buf += pack((IC_OFFSET_X << 24) | ox)
            buf += pack((IC_OFFSET_Y << 24) | oy)
            ring = rel + rel[:1] if s.close_polygons else rel
            buf += pack((IC_POLYGON << 24) | (POLYGON_CLEAR << 16) | len(ring))
            for x, y in ring:
                buf += pack(((y & 0xFFFF) << 16) | (x & 0xFFFF))
            buf += pack(act_poly)
        acc["written"] += len(items)
        prev_clock = None
        for main_x, main_y, ox, oy, rel, dose, rdx, ni, rdy, nj in afields.get((row, col), ()):
            clock = _clock(dose)
            if clock != prev_clock:
                buf += pack((IC_FREQ_LSW << 24) | (clock & 0xFFFF))
                buf += pack((IC_FREQ_MSW << 24) | (clock >> 16))
                buf += pack((IC_MSF << 24) | s.bss_u)
                prev_clock = clock
            buf += pack((IC_MAIN_X << 24) | main_x)
            buf += pack((IC_MAIN_Y << 24) | main_y)
            buf += pack((IC_OFFSET_X << 24) | ox)
            buf += pack((IC_OFFSET_Y << 24) | oy)
            act = act_poly
            if ni > 1:
                buf += pack((IC_REP1_X << 24) | rdx)
                buf += pack(IC_REP1_Y << 24)
                buf += pack((IC_REP1_CNT << 24) | (ni - 1))
                act |= ACT_MAINREP1
            if nj > 1:
                buf += pack(IC_REP2_X << 24)
                buf += pack((IC_REP2_Y << 24) | rdy)
                buf += pack((IC_REP2_CNT << 24) | (nj - 1))
                act |= ACT_MAINREP2
            ring = rel + rel[:1] if s.close_polygons else rel
            buf += pack((IC_POLYGON << 24) | (POLYGON_CLEAR << 16) | len(ring))
            for x, y in ring:
                buf += pack(((y & 0xFFFF) << 16) | (x & 0xFFFF))
            buf += pack(act)
            acc["array_groups"] += 1
            acc["groups"] += ni * nj
            acc["written"] += ni * nj
        le = bytes(buf) + (vec.tobytes() if vec is not None else b"")
        acc["bytes"] = acc.get("bytes", 0) + len(le)
        yield s.um(fcx - L["cx"]), s.um(fcy - L["cy"]), le


# --------------------------------------------------------------------------
# Reader
# --------------------------------------------------------------------------
def _cstr(b):
    return b.split(b"\0", 1)[0].decode("latin-1")


def read_header(raw):
    vals = struct.unpack(_HDR_FMT, raw[:struct.calcsize(_HDR_FMT)])
    h = dict(zip(_HDR_NAMES, vals))
    h["Title"], h["Version"] = _cstr(h["Title"]), _cstr(h["Version"])
    uo = h["HeaderOffset"] or HEADER_SIZE
    u = dict(zip(_USER_NAMES, struct.unpack(_USER_FMT, raw[uo:uo + struct.calcsize(_USER_FMT)])))
    return h, {k: _cstr(v) for k, v in u.items()}


def _trapezium(st, val):
    """Corner offsets (sub LSB) of a trapezium record, relative to its origin.
    Shifts are slopes in units of 1/16384; signs follow the reference converter."""
    b, h = st["base"], st["height"]
    lt = 0 if val & ACT_LT90 else (16384 if val & 0x10 else st["slt"])
    rb = 0 if val & ACT_RB90 else (16384 if val & 0x20 else st["srb"])
    ltneg, rbneg = val & 0x40, val & 0x80
    if val & ACT_ORIENT_Y:                    # sloped top (lt) and bottom (rb) edges
        top = b * lt / 16384.0 * (1 if ltneg else -1)
        bot = b * rb / 16384.0 * (1 if rbneg else -1)
        return [(0, 0), (b, bot), (b, h + top), (0, h)]
    left = h * lt / 16384.0 * (-1 if ltneg else 1)      # sloped left (lt) and right (rb)
    right = h * rb / 16384.0 * (-1 if rbneg else 1)
    return [(0, 0), (b, 0), (b + right, h), (left, h)]


def read_gpf(path, max_shapes=None):
    """Parse a GPF file. Returns dict(header, user, fields, shapes, counts).

    shapes: list of dict(pts=[(x_um, y_um)...], dose, field, main, rep, kind);
    coordinates are relative to the pattern centre (the GPF origin). Polygons
    and trapezia are decoded; other shapes (ellipses, circles) are only counted.
    Reading stops once max_shapes shapes are decoded (counts["truncated"]).
    """
    raw = open(path, "rb").read()
    h, user = read_header(raw)
    if not h["Title"].startswith("Generic Pattern Format"):
        raise ValueError("not a GPF file (bad title)")
    mfr, sfr = h["MainFieldResolutionX"], h["SubFieldResolutionX"]
    mid = 1 << (h["NrMainFieldBits"] - 1) if h["NrMainFieldBits"] else MAIN_MID
    fields, shapes, counts = [], [], Counter()
    for i in range(h["NrMainFields"]):
        o = h["IndexOffset"] + i * _INDEX_SIZE
        fx, fy, fz, start, end, flags = struct.unpack(_INDEX_FMT, raw[o:o + _INDEX_SIZE])
        fields.append(dict(x=fx, y=fy, start=start, end=end, flags=flags))
    sgn = lambda v: v - (1 << 24) if v & 0x800000 else v
    done = False
    for fi, f in enumerate(fields):
        if done:
            break
        if f["end"] > len(raw) or (f["end"] - f["start"]) % 4:
            counts["bad_field_block"] += 1
            continue
        st = dict(mx=mid, my=mid, ox=0, oy=0, fl=0, fm=0x8000, base=0, height=0,
                  slt=0, srb=0, r1=[0, 0, 0], r2=[0, 0, 0])
        poly, carry = None, []
        for block in _iter_blocks(raw, f["start"], f["end"]):
            counts["blocks"] += 1
            words = carry + block if carry else block
            carry = []
            k, nw = 0, len(words)
            while k < nw:
                w = words[k]
                ic, val = w >> 24, w & 0xFFFFFF
                if ic == IC_POLYGON and k + 1 + (val & 0xFFFF) > nw:
                    counts["polygon_split_across_blocks"] += 1   # cjob rejects this
                    carry = words[k:]             # read on anyway, for inspection
                    break
                k += 1
                counts[IC_NAMES.get(ic, f"IC_0x{ic:02X}")] += 1
                if ic == IC_MAIN_X: st["mx"] = val
                elif ic == IC_MAIN_Y: st["my"] = val
                elif ic == IC_OFFSET_X: st["ox"] = val
                elif ic == IC_OFFSET_Y: st["oy"] = val
                elif ic == IC_FREQ_LSW: st["fl"] = val & 0xFFFF
                elif ic == IC_FREQ_MSW: st["fm"] = val & 0xFFFF
                elif ic == IC_REP1_X: st["r1"][0] = sgn(val)
                elif ic == IC_REP1_Y: st["r1"][1] = sgn(val)
                elif ic == IC_REP1_CNT: st["r1"][2] = val
                elif ic == IC_REP2_X: st["r2"][0] = sgn(val)
                elif ic == IC_REP2_Y: st["r2"][1] = sgn(val)
                elif ic == IC_REP2_CNT: st["r2"][2] = val
                elif ic == IC_BASE: st["base"] = val
                elif ic == IC_HEIGHT: st["height"] = val
                elif ic == IC_SHIFT_LT: st["slt"] = val
                elif ic == IC_SHIFT_RB: st["srb"] = val
                elif ic == IC_POLYGON:
                    n = val & 0xFFFF
                    poly = []
                    for cw in words[k:k + n]:
                        x, y = cw & 0xFFFF, cw >> 16
                        poly.append((x - 65536 if x & 0x8000 else x,
                                     y - 65536 if y & 0x8000 else y))
                    k += n
                elif ic == IC_ACTIVATE:
                    sid = (val >> 19) & 0x1F
                    clock = (st["fm"] << 16) | st["fl"]
                    dose = 2147483648.0 / clock if clock else float("nan")
                    X0 = f["x"] + (st["mx"] - mid) * mfr + st["ox"] * sfr
                    Y0 = f["y"] + (st["my"] - mid) * mfr + st["oy"] * sfr
                    n1 = st["r1"][2] + 1 if val & ACT_MAINREP1 else 1
                    n2 = st["r2"][2] + 1 if val & ACT_MAINREP2 else 1
                    rep_ = None
                    explicit_vectors = any(st["r1"][:2]) or any(st["r2"][:2])
                    if n1 * n2 > 1 and explicit_vectors:
                        rep_ = (st["r1"][0] * mfr, st["r1"][1] * mfr, n1,
                                st["r2"][0] * mfr, st["r2"][1] * mfr, n2)
                    elif n1 * n2 > 1:
                        counts["shapes_with_implicit_repeat_not_expanded"] += 1
                    counts["instances"] += n1 * n2
                    if val & 0x300:
                        counts["shapes_with_subfield_repeat_not_expanded"] += 1
                    kind = SHAPE_NAMES.get(sid, f"id{sid}")
                    counts["shape_" + kind] += 1
                    pts = None
                    if sid == SHAPE_POLYGON and poly is not None:
                        if len(poly) > 3 and poly[0] == poly[-1]:
                            poly = poly[:-1]
                        pts = [(X0 + x * sfr, Y0 + y * sfr) for x, y in poly]
                    elif sid == SHAPE_TRAPEZIUM:
                        pts = [(X0 + x * sfr, Y0 + y * sfr) for x, y in _trapezium(st, val)]
                    else:
                        counts["not_decoded"] += 1
                    if pts:
                        shapes.append(dict(pts=pts, dose=dose, field=fi, kind=kind,
                                           main=(st["mx"], st["my"]), rep=rep_))
                        if max_shapes is not None and len(shapes) >= max_shapes:
                            counts["truncated"] = 1
                            done = True
                            break
                    poly = None
            if done:
                break
    return dict(header=h, user=user, fields=fields, shapes=shapes, counts=counts)


def expand(shapes, limit=2_000_000):
    """Replace repeated shapes by their instances (up to limit shapes)."""
    out = []
    for sh in shapes:
        r = sh.get("rep")
        if not r:
            out.append(sh)
            continue
        ax, ay, n1, bx, by, n2 = r
        for j in range(n2):
            for i in range(n1):
                tx, ty = i * ax + j * bx, i * ay + j * by
                out.append(dict(sh, rep=None, pts=[(x + tx, y + ty) for x, y in sh["pts"]]))
                if len(out) >= limit:
                    return out
    return out


def info(path, out=sys.stdout, max_shapes=3_000_000):
    g = read_gpf(path, max_shapes=max_shapes)
    h = g["header"]
    p = lambda *a: print(*a, file=out)
    p(f"File            : {path}")
    p(f"Title / version : {h['Title']!r} / {h['Version']!r}")
    for k, v in g["user"].items():
        p(f"{k:16s}: {v}")
    mfr, sfr = h["MainFieldResolutionX"], h["SubFieldResolutionX"]
    p(f"Main / sub LSB  : {mfr * 1000:g} nm / {sfr * 1000:g} nm "
      f"({h['NrMainFieldBits']} / {h['NrSubFieldBits']} bits)")
    p(f"Beam step size  : {h['BeamStepSizeX']} sub LSB = {h['BeamStepSizeX'] * sfr * 1000:g} nm")
    p(f"Main field      : {h['MainFieldSizeX'] * mfr * h['ResolutionX']:g} x "
      f"{h['MainFieldSizeY'] * mfr * h['ResolutionY']:g} um")
    p(f"Sub field       : {h['SubFieldSizeX'] * sfr:g} x {h['SubFieldSizeY'] * sfr:g} um "
      "(if GPF >= 1.46 units)")
    p(f"Pattern size    : {h['PatternSizeX'] * mfr * h['ResolutionX']:g} x "
      f"{h['PatternSizeY'] * mfr * h['ResolutionY']:g} um")
    p(f"High tension    : {h['HighTension'] / 1e6:g} kV")
    p(f"ShapeTypes      : 0x{h['ShapeTypes']:X}   FractureStyle: 0x{h['FractureStyle']:08X}")
    p(f"Freq factors    : n={h['NrFreqFactors']}  dose range "
      f"{2147483648.0 / h['MaxFreqFactor'] if h['MaxFreqFactor'] else float('nan'):.4g} .. "
      f"{2147483648.0 / h['MinFreqFactor'] if h['MinFreqFactor'] else float('nan'):.4g}")
    p(f"PixelTime       : {h['PixelTime']}")
    p(f"Offsets         : user header {h['HeaderOffset']}, index {h['IndexOffset']}, "
      f"file size {h['FileSize']}, zip block {h['LargestZipBlockSize']}")
    p(f"Main fields     : {h['NrMainFields']}")
    for i, f in enumerate(g["fields"][:12]):
        p(f"   field {i + 1:3d}: centre ({f['x']:10.3f}, {f['y']:10.3f}) um, "
          f"{(f['end'] - f['start']) // 4} records")
    if len(g["fields"]) > 12:
        p(f"   ... {len(g['fields']) - 12} more")
    if g["counts"].get("truncated"):
        p(f"Record counts   : (first {max_shapes} shapes only)")
    p("Record counts   :")
    for k, v in sorted(g["counts"].items()):
        p(f"   {k:34s}{v}")
    return g


def dump(path, limit=200, out=sys.stdout):
    """Readable record listing (own text layout, NOT Raith GTX syntax)."""
    raw = open(path, "rb").read()
    h, _ = read_header(raw)
    n = 0
    for i in range(h["NrMainFields"]):
        o = h["IndexOffset"] + i * _INDEX_SIZE
        fx, fy, _, start, end, _ = struct.unpack(_INDEX_FMT, raw[o:o + _INDEX_SIZE])
        print(f"# field {i + 1} centre=({fx:.4f},{fy:.4f}) um bytes {start}..{end}", file=out)
        for words in _iter_blocks(raw, start, end):
            k = 0
            while k < len(words) and n < limit:
                w = words[k]; k += 1; n += 1
                ic, val = w >> 24, w & 0xFFFFFF
                line = f"{w:08X}  {IC_NAMES.get(ic, '?'):12s} {val}"
                if ic == IC_POLYGON:
                    c = words[k:k + (val & 0xFFFF)]
                    k += len(c)
                    line += "  " + " ".join(f"({cw & 0xFFFF},{cw >> 16})" for cw in c)
                elif ic == IC_ACTIVATE:
                    sid = (val >> 19) & 0x1F
                    line += f"  {SHAPE_NAMES.get(sid, sid)} flags=0x{val & 0x7FFFF:05X}"
                print(line, file=out)
            if n >= limit:
                print("# ... truncated", file=out)
                return


def plot(path, png=None, window_um=None, max_shapes=400000):
    """Preview of what the file contains (decoded from the binary)."""
    import matplotlib
    matplotlib.use("Agg" if png else matplotlib.get_backend())
    import matplotlib.pyplot as plt
    from matplotlib.collections import PolyCollection
    g = read_gpf(path, max_shapes=max_shapes)
    h = g["header"]
    shapes = expand(g["shapes"], max_shapes)
    if window_um:
        x0, y0, x1, y1 = window_um
        shapes = [s for s in shapes
                  if any(x0 <= x <= x1 and y0 <= y <= y1 for x, y in s["pts"])]
    fig, ax = plt.subplots(figsize=(8, 8), dpi=150)
    doses = np.array([s["dose"] for s in shapes]) if shapes else np.array([1.0])
    pc = PolyCollection([s["pts"] for s in shapes], array=doses, cmap="viridis",
                        edgecolors="k", linewidths=0.15)
    if doses.min() == doses.max():
        pc.set_clim(doses.min() - 0.5, doses.max() + 0.5)
    ax.add_collection(pc)
    fw = h["MainFieldSizeX"] * h["MainFieldResolutionX"] * max(1, h["ResolutionX"])
    fh_ = h["MainFieldSizeY"] * h["MainFieldResolutionY"] * max(1, h["ResolutionY"])
    for f in g["fields"]:
        ax.add_patch(plt.Rectangle((f["x"] - fw / 2, f["y"] - fh_ / 2), fw, fh_,
                                   fill=False, ec="tab:red", lw=0.8, ls="--"))
    ax.autoscale()
    if window_um:
        ax.set_xlim(window_um[0], window_um[2]); ax.set_ylim(window_um[1], window_um[3])
    ax.set_aspect("equal")
    ax.set_xlabel("x (um), GPF origin = pattern centre"); ax.set_ylabel("y (um)")
    ax.set_title(f"{g['user']['PatternName']}: {len(shapes)} shapes, "
                 f"{h['NrMainFields']} field(s) (red dashed)")
    fig.colorbar(pc, ax=ax, label="relative dose", shrink=0.8)
    if png:
        fig.savefig(png, bbox_inches="tight")
        plt.close(fig)
    else:
        plt.show()
    return g


def verify(pattern: Pattern, path, settings: Settings):
    """Compare the union of decoded shapes with the union of the input shapes.

    Returns dict(area_in, area_out, xor_area) in um^2. Use on small/medium files.
    """
    import shapely
    s = settings.validate()
    L = pattern._layout(s)
    cx, cy = s.um(L["cx"]), s.um(L["cy"])
    polys = [shapely.Polygon(p, h) for p, _, h in pattern.shapes]
    for a in pattern.arrays:
        if "sites" in a:
            polys += [shapely.Polygon(p + t, [h + t for h in hs or []])
                      for t in a["sites"] for p, _, hs in a["cell"].shapes]
            continue
        for j in range(a["ny"]):
            for i in range(a["nx"]):
                t = (a["x0"] + i * a["dx"], a["y0"] + j * a["dy"])
                polys += [shapely.Polygon(p + t, [h + t for h in hs or []])
                          for p, _, hs in a["cell"].shapes]
    a_ = shapely.union_all([shapely.make_valid(p) for p in polys])
    shapes = expand(read_gpf(path)["shapes"])
    b = shapely.union_all([shapely.Polygon([(x + cx, y + cy) for x, y in sh["pts"]])
                           for sh in shapes])
    overlap = sum(shapely.Polygon(sh["pts"]).area for sh in shapes) - b.area
    return dict(area_in=a_.area, area_out=b.area, xor_area=a_.symmetric_difference(b).area,
                overlap_between_pieces=overlap, shapes_out=len(shapes))


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------
def _settings_from(a):
    return Settings(bss_nm=a.bss, main_lsb_nm=a.lsb, field_um=a.field,
                    subfield_um=a.subfield, voltage_kv=a.kv, version=a.gpf_version,
                    extent_um=tuple(a.extent) if a.extent else None,
                    array_mode=a.arrays, compress=not a.no_compress,
                    pec_beta_um=a.pec_beta, pec_eta=a.pec_eta, pec_alpha_nm=a.pec_alpha)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="gpfgen", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("gds", help="convert a GDS/OASIS file to GPF")
    g.add_argument("input")
    g.add_argument("-o", "--output", required=True)
    g.add_argument("--cell")
    g.add_argument("--dose", action="append", default=[], metavar="LAYER/DT=DOSE",
                   help="layer/datatype to expose and its relative dose (repeatable); "
                        "default: all layers at dose 1")
    g.add_argument("--bss", type=float, default=2.0, help="beam step size, nm")
    g.add_argument("--lsb", type=float, default=0.5, help="main-field LSB, nm")
    g.add_argument("--field", type=float, default=520.0, help="main field size, um")
    g.add_argument("--subfield", type=float, default=4.52, help="sub-field size, um")
    g.add_argument("--arrays", choices=("subfield", "repeat"), default="subfield",
                   help="how arrays are written (repeat = tiny file, experimental)")
    g.add_argument("--no-compress", action="store_true", help="plain records, no zlib blocks")
    g.add_argument("--kv", type=int, default=100)
    g.add_argument("--gpf-version", default="1.46 UPG")
    g.add_argument("--extent", type=float, nargs=4, metavar=("LLX", "LLY", "URX", "URY"))
    g.add_argument("--pec-beta", type=float, help="enable PEC: backscatter range, um")
    g.add_argument("--pec-eta", type=float, default=0.6)
    g.add_argument("--pec-alpha", type=float, default=10.0, help="forward range, nm")
    g.add_argument("--flatten", action="store_true",
                   help="expand GDS arrays instead of writing them as repetitions")
    g.add_argument("--merge", action="store_true",
                   help="fuse overlapping shapes of equal dose before fracturing")
    i = sub.add_parser("info", help="print header, fields and record statistics")
    i.add_argument("file")
    d = sub.add_parser("dump", help="list the first records in readable form")
    d.add_argument("file"); d.add_argument("-n", type=int, default=200)
    p = sub.add_parser("plot", help="render the decoded content to a PNG")
    p.add_argument("file"); p.add_argument("-o", "--output")
    p.add_argument("--window", type=float, nargs=4, metavar=("X0", "Y0", "X1", "Y1"))
    a = ap.parse_args(argv)
    if a.cmd == "gds":
        doses = None
        if a.dose:
            doses = {}
            for item in a.dose:
                k, v = item.split("=")
                l, dt = (k.split("/") + ["0"])[:2]
                doses[(int(l), int(dt))] = float(v)
        pat = Pattern()
        n = pat.add_gds(a.input, a.cell, doses, keep_arrays=not a.flatten)
        print(f"{n} polygons read from {a.input}, {len(pat.arrays)} array(s), "
              f"{pat.instances()} shapes once expanded")
        if a.merge:
            print(f"{pat.merge_overlaps()} shapes after merging overlaps")
        s = _settings_from(a)
        s.source_format = "GDS"
        for k, v in pat.write_gpf(a.output, s).items():
            print(f"  {k:24s}{v}")
    elif a.cmd == "info":
        info(a.file)
    elif a.cmd == "dump":
        dump(a.file, a.n)
    elif a.cmd == "plot":
        plot(a.file, a.output or a.file.rsplit(".", 1)[0] + ".png", a.window)


if __name__ == "__main__":
    main()
