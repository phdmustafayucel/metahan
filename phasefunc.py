"""
phasefunc : optical functions for metasurfaces (lens, deflector, vortex, axicon, hologram).

A metasurface may carry a "func" entry (lengths in micrometres, angles in degrees):

    {"kind": "lens", "wavelength": 0.633, "focal": 100,
     "mode": "rotation", "sign": 1, "levels": 16}

kind       lens (focal), deflector (angle, dir), vortex (charge, optional focal),
           axicon (angle), hologram (image, fov, tilt, invert)
mode       "rotation": geometric phase, the whole cell turns by sign * phase / 2
           "table": the size of one atom is read from a simulation table
table      {"rows": [[...], ...], "map": {"w": 0, "h": 1}, "phase": 2, "trans": 3 or null,
            "unit": "deg" | "rad" | "turn", "amp": false}   sizes in nm in the rows
atom       index of the atom whose size varies (table mode)
levels     number of phase steps over 2 pi

Phase convention: exp(i(kx - wt)), so a phase growing with x sends light towards +x.
"""
from __future__ import annotations

import base64
import functools
import json
import math

import numpy as np

KINDS = ("lens", "deflector", "vortex", "axicon", "hologram")
TAU = 2 * math.pi


def active(ms):
    f = ms.get("func") or {}
    return f if f.get("kind") in KINDS else None


def smooth_phase(f, x, y):
    """Unwrapped phase in radians, without the vortex and hologram parts."""
    k = TAU / float(f.get("wavelength", 0.633))
    kind = f["kind"]
    r2 = x * x + y * y
    if kind == "lens" or (kind == "vortex" and float(f.get("focal") or 0)):
        fo = float(f.get("focal") or 0)
        if not fo:
            raise ValueError("lentille : la distance focale doit être différente de zéro")
        return -math.copysign(k, fo) * (np.sqrt(r2 + fo * fo) - abs(fo))
    if kind == "deflector":
        a, d = math.radians(float(f.get("angle", 10))), math.radians(float(f.get("dir", 0)))
        return k * math.sin(a) * (x * math.cos(d) + y * math.sin(d))
    if kind == "axicon":
        return -k * math.sin(math.radians(float(f.get("angle", 10)))) * np.sqrt(r2)
    return np.zeros(np.broadcast(x, y).shape)


def phase(f, x, y, ms=None):
    """Target phase in [0, 2 pi) at frame coordinates (um from the frame centre)."""
    p = smooth_phase(f, x, y)
    if f["kind"] == "vortex":
        p = p + float(f.get("charge", 1)) * np.arctan2(y, x)
    elif f["kind"] == "hologram":
        g, px, py = hologram(ms)
        i = np.floor(x / px + 1e-6).astype(np.int64) % g.shape[1]
        j = np.floor(y / py + 1e-6).astype(np.int64) % g.shape[0]
        p = g[j, i]
    return np.mod(p, TAU)


def hologram(ms):
    f, L, fr = ms["func"], ms["lattice"], ms["frame"]
    if L.get("type") not in ("square", "rectangular") or float(L.get("angle", 0) or 0):
        raise ValueError("l'hologramme demande un réseau carré ou rectangulaire, non tourné")
    if not f.get("image"):
        raise ValueError("hologramme : choisissez une image")
    px = float(L.get("px", 0.5))
    py = px if L["type"] == "square" else float(L.get("py", px))
    w = float(fr["w"])
    h = w if fr.get("shape") in ("square", "circle") else float(fr["h"])
    size = [int(min(512, max(32, 2 * round(v / 2)))) for v in (w / px, h / py)]
    g = _gs(json.dumps(f["image"], sort_keys=True), size[0], size[1], px, py, float(f.get("wavelength", 0.633)),
            float(f.get("fov", 20)), float(f.get("tilt", 0)), bool(f.get("invert")))
    return g, px, py


def hologram_target(img, nx, ny, px, py, lam, fov, tilt, invert):
    """Wanted far-field amplitude on the FFT grid (rows: v, columns: u)."""
    a = np.frombuffer(base64.b64decode(img["data"]), dtype=np.uint8).reshape(img["h"], img["w"]) / 255.0
    if invert:
        a = 1 - a
    sx = lam * np.fft.fftfreq(nx, px)                       # direction sines of every order
    sy = lam * np.fft.fftfreq(ny, py)
    hx = math.sin(math.radians(fov) / 2)
    hy = hx * img["h"] / img["w"]
    t = math.sin(math.radians(tilt))
    if abs(t) + hx > min(1.0, lam / (2 * px)) or hy > min(1.0, lam / (2 * py)):
        raise ValueError("hologramme : l'image dépasse l'angle atteignable avec ce pas ; réduisez l'angle de l'image")
    u, v = (sx - t) / hx, sy / hy
    c = np.floor((u + 1) / 2 * img["w"]).astype(int)
    r = np.floor((1 - v) / 2 * img["h"]).astype(int)        # first image row at the top (+y)
    ok = ((c >= 0) & (c < img["w"]))[None, :] & ((r >= 0) & (r < img["h"]))[:, None]
    T = np.where(ok, a[np.clip(r, 0, img["h"] - 1)][:, np.clip(c, 0, img["w"] - 1)], 0.0)
    if T.max() <= 0:
        raise ValueError("hologramme : l'image est entièrement noire, ou trop petite pour ce cadre")
    return np.sqrt(T)


@functools.lru_cache(maxsize=8)
def _gs(img_json, nx, ny, px, py, lam, fov, tilt, invert):
    """Gerchberg-Saxton: phase-only tile whose far field is the image."""
    T = hologram_target(json.loads(img_json), nx, ny, px, py, lam, fov, tilt, invert)
    ph = np.random.default_rng(0).uniform(0, TAU, T.shape)   # fixed seed: same design every time
    for _ in range(40):
        near = np.angle(np.fft.ifft2(T * np.exp(1j * ph)))
        ph = np.angle(np.fft.fft2(np.exp(1j * near)))
    return np.mod(np.angle(np.fft.ifft2(T * np.exp(1j * ph))), TAU)


def table_columns(f):
    """Sizes (um), phase (rad) and amplitude read from the simulation table."""
    t = f.get("table") or {}
    rows, mp = t.get("rows") or [], {k: c for k, c in (t.get("map") or {}).items() if c is not None}
    if not rows:
        raise ValueError("chargez une table de simulation (CSV) : la phase et la transmission de chaque taille d'atome")
    if not mp or t.get("phase") is None:
        raise ValueError("table de simulation : indiquez la colonne de taille et la colonne de phase")
    A = np.asarray(rows, dtype=float)
    ph = A[:, int(t["phase"])] * {"deg": math.pi / 180, "rad": 1.0, "turn": TAU}[t.get("unit", "deg")]
    amp = np.ones(len(A))
    if t.get("trans") is not None:
        amp = np.clip(A[:, int(t["trans"])], 0, None)
        amp = amp if t.get("amp") else np.sqrt(amp)
    return {k: A[:, int(c)] / 1000 for k, c in mp.items()}, ph, amp


def variants(ms):
    """Distinct cells used by the function. Returns (list of atom lists,
    array level -> cell, info for the checks)."""
    f = active(ms)
    n = int(min(64, max(2, int(f.get("levels", 16)))))
    want = np.arange(n) * TAU / n
    if f.get("mode", "rotation") == "rotation":
        sg = -1.0 if float(f.get("sign", 1)) < 0 else 1.0
        cells = [turned(ms["atoms"], sg * math.degrees(w) / 2) for w in want]
        return cells, np.arange(n), dict(levels=n)
    sizes, ph, amp = table_columns(f)
    k = int(f.get("atom", 0))
    if k >= len(ms["atoms"]):
        raise ValueError("table de simulation : l'atome choisi n'existe plus")
    err = np.abs(np.exp(1j * want)[:, None] - amp * np.exp(1j * ph)[None, :])
    best = err.argmin(axis=1)
    used, lut = np.unique(best, return_inverse=True)
    cells = []
    for row in used:
        atoms = [dict(a) for a in ms["atoms"]]
        for key, col in sizes.items():
            atoms[k][key] = float(col[row])
        cells.append(atoms)
    dphi = np.degrees(np.abs(np.angle(np.exp(1j * (ph[best] - want)))))
    return cells, lut.reshape(-1), dict(levels=n, phase_error_deg=float(dphi.max()), amplitude_min=float(amp[used].min()),
                                        cells=len(used))


def turned(atoms, deg):
    """The whole cell turned around its lattice site."""
    if not deg:
        return [dict(a) for a in atoms]
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    out = []
    for a in atoms:
        x, y = float(a.get("x", 0) or 0), float(a.get("y", 0) or 0)
        out.append(dict(a, x=c * x - s * y, y=s * x + c * y, angle=float(a.get("angle", 0) or 0) + deg))
    return out


def level(ph, n):
    return np.rint(ph / TAU * n).astype(np.int64) % n
