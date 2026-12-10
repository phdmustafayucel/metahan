"""
simulate : RCWA simulations of a metasurface from the drawing, for the interface.

Request (lengths in micrometres, angles in degrees):
    {"ms": metasurface (lattice, atoms, func),
     "stack": {"atom": material, "height": 0.6, "fill": material or null (= cover),
               "substrate": material, "cover": material,
               "films": [{"material": m, "h": 0.05}, ...]       from the substrate up
               "side": "substrate" | "cover"},                  where the light comes from
     "source": {"wl": 0.633, "theta": 0, "phi": 0},
     "sweep": [{"var": "wl"|"theta"|"phi"|"height"|"px"|"py"|"a0.w"..., "from", "to", "n"}, ...],
     "orders": 121}

Result for every point: the propagating diffraction orders, each with its Jones matrix
J[out][in] in the (p, s) bases of the incident and outgoing waves, scaled so that |J e|^2
is the share of the incident power carried by that order. Everything else (totals, co- and
cross-polarisation, circular bases, phase, dB) follows on the screen without new solves.
"""
from __future__ import annotations

import itertools
import json
import math
import threading
import time
import uuid

import numpy as np

import gdsdesign as D
import materials as MAT
import phasefunc as F
import rcwa as R

MAX_POINTS = 100_000      # sweeps are solved in passes (memory bounded); ~350 bytes of result per point
LENGTH_VARS = ("wl", "height", "px", "py")


def _deg(v):
    return math.radians(float(v or 0))


def sweep_values(sw):
    out = []
    for s in sw or []:
        if not s or not s.get("var"):
            continue
        n = int(max(1, min(2000, int(s.get("n", 1)))))
        out.append((s["var"], np.linspace(float(s["from"]), float(s["to"]), n)))
    return out


def apply(var, v, ms, stack, src):
    """Copy of the inputs with one variable changed."""
    if var == "wl":
        src = dict(src, wl=v)
    elif var in ("theta", "phi"):
        src = dict(src, **{var: v})
    elif var == "height":
        stack = dict(stack, height=v)
    elif var in ("px", "py"):
        ms = dict(ms, lattice=dict(ms["lattice"], **{var: v}))
    elif var.startswith("a") and "." in var:
        i, key = var[1:].split(".", 1)
        atoms = [dict(a) for a in ms["atoms"]]
        atoms[int(i)][key] = v
        ms = dict(ms, atoms=atoms)
    else:
        raise ValueError(f"variable de balayage inconnue : {var}")
    return ms, stack, src


def _check(ms, stack, src):
    if not ms.get("atoms"):
        raise ValueError("cette métasurface n'a pas de méta-atome")
    for k, msg in (("atom", "choisissez le matériau des méta-atomes"), ("substrate", "choisissez le matériau du substrat"),
                   ("cover", "choisissez le matériau du milieu au-dessus")):
        if not stack.get(k):
            raise ValueError(msg)
    if float(stack.get("height", 0) or 0) <= 0:
        raise ValueError("indiquez la hauteur des méta-atomes")
    if float(src.get("wl", 0) or 0) <= 0:
        raise ValueError("indiquez la longueur d'onde")


class Cache:
    """Fourier matrices of the cell, shared by points with the same geometry."""

    def __init__(self, orders):
        self.orders, self.geo, self.hm = int(orders), {}, {}

    def lattice(self, lat):
        key = json.dumps(lat, sort_keys=True)
        if key not in self.hm:
            a1, a2 = D.lattice_vectors(lat)
            hm = R.harmonics(a1, a2, self.orders)
            b1, b2 = R.reciprocal(a1, a2)
            self.hm[key] = (a1, a2, hm, hm[:, :1] * b1 + hm[:, 1:] * b2)
        return self.hm[key]

    def conv(self, ms):
        key = json.dumps([ms["lattice"], ms["atoms"]], sort_keys=True)
        if key not in self.geo:
            a1, a2, hm, _ = self.lattice(ms["lattice"])
            polys = [(p, h) for p, h, _, _ in D.unit_cell(dict(atoms=ms["atoms"], merge=True))]
            m = int(np.abs(hm).max())
            N = max(128, 1 << int(math.ceil(math.log2(4 * m + 4))))
            cov = R.coverage(polys, a1, a2, N)
            if len(self.geo) >= 64:                     # long size sweeps: keep memory bounded
                self.geo.clear()
            self.geo[key] = (R.conv_matrix(R.fourier(cov), hm), float(cov.mean()))
        return self.geo[key]


def build_points(q):
    """List of (ms, stack, src) and the sweep axes."""
    ms, stack, src = q["ms"], q["stack"], q["source"]
    axes = sweep_values(q.get("sweep"))
    total = int(np.prod([len(v) for _, v in axes])) if axes else 1
    if total > MAX_POINTS:
        raise ValueError(f"trop de points ({total}) : {MAX_POINTS} au maximum")
    pts = []
    for combo in itertools.product(*[v for _, v in axes]) if axes else [()]:
        m, st, s = ms, stack, src
        for (var, _), v in zip(axes, combo):
            m, st, s = apply(var, float(v), m, st, s)
        pts.append((m, st, s))
    _check(*pts[0])
    return pts, axes


def _media(st, wl):
    """Complex indices of the incidence medium, the layers (from the incidence side) and the exit."""
    n = lambda m: MAT.index(m, wl)[0]
    films = [(n(f["material"]), float(f["h"])) for f in st.get("films") or [] if float(f.get("h", 0) or 0) > 0]
    sub, cov = n(st["substrate"]), n(st["cover"])
    atom, fill = n(st["atom"]), n(st.get("fill") or st["cover"])
    pillar = ("p", atom, fill, float(st["height"]))
    if st.get("side", "substrate") == "substrate":
        return sub, [("u", f, h) for f, h in films] + [pillar], cov
    return cov, [pillar] + [("u", f, h) for f, h in reversed(films)], sub


def solve_points(pts, orders, be, progress=None, cancel=None):
    """Runs every point; points that share a lattice are solved together."""
    cache = Cache(orders)
    groups = {}
    for i, (ms, st, src) in enumerate(pts):
        groups.setdefault(json.dumps(ms["lattice"], sort_keys=True), []).append(i)
    res = [None] * len(pts)
    M = len(cache.lattice(pts[0][0]["lattice"])[2])
    step = max(32, int(4e8 // (16 * M * M)))          # points per pass: bounds the memory of the Fourier matrices
    for gidx in groups.values():
        for c0 in range(0, len(gidx), step):
            idx = gidx[c0:c0 + step]
            a1, a2, hm, G = cache.lattice(pts[idx[0]][0]["lattice"])
            k0, kx, ky, ein, eout, layers = [], [], [], [], [], None
            for i in idx:
                ms, st, src = pts[i]
                wl = float(src["wl"])
                nin, lay, nout = _media(st, wl)
                if abs(nin.imag) > 1e-9:
                    raise ValueError("le milieu d'où vient la lumière doit être transparent (k = 0)")
                th, ph = _deg(src.get("theta")), _deg(src.get("phi"))
                k0.append(2 * math.pi / wl)
                kx.append(nin.real * math.sin(th) * math.cos(ph))
                ky.append(nin.real * math.sin(th) * math.sin(ph))
                ein.append(nin ** 2)
                eout.append(nout ** 2)
                if layers is None:
                    layers = [dict(h=[], conv=[]) if L[0] == "p" else dict(h=[], eps=[]) for L in lay]
                for L, d in zip(lay, layers):
                    if L[0] == "p":
                        C, _ = cache.conv(ms)
                        d["h"].append(L[3])
                        d["conv"].append(L[2] ** 2 * np.eye(len(G)) + (L[1] ** 2 - L[2] ** 2) * C)
                    else:
                        d["h"].append(L[2])
                        d["eps"].append(L[1] ** 2)
            P = dict(k0=np.array(k0), kx=np.array(kx), ky=np.array(ky), eps_in=np.array(ein), eps_out=np.array(eout), G=G,
                     layers=[{k: np.array(v) for k, v in d.items()} for d in layers])
            out = R.run(be, P, progress, cancel)
            if out is None:
                return None
            for j, i in enumerate(idx):
                res[i] = _orders(out, j, hm)
            del P, out
    return res


def _orders(o, j, hm):
    """Propagating orders of point j, with their power-scaled Jones matrices."""
    kzi = o["kz_inc"][j]
    keep = []
    for side, kz in (("t", o["Kz_out"][j]), ("r", o["Kz_in"][j])):
        prop = (np.abs(kz.imag) < 1e-7 * (1 + np.abs(kz))) & (np.abs(kz.real) > 1e-9)
        for i in np.nonzero(prop)[0]:
            kx, ky, kzr = o["Kx"][j, i], o["Ky"][j, i], kz[i].real
            s, p = R.pol_vectors([kx], [ky], [kzr])
            f = o[side][j][:, :, i]                                     # (2 inputs, 3)
            J = np.array([[f[c] @ p[0] for c in (0, 1)], [f[c] @ s[0] for c in (0, 1)]]) * math.sqrt(abs(kzr) / kzi)
            if np.abs(J).max() < 1e-7:
                continue
            keep.append(dict(side=side, m=int(-hm[i, 0]), n=int(-hm[i, 1]), kx=round(float(kx), 6), ky=round(float(ky), 6),
                             J=[round(float(v), 7) for z in J.ravel() for v in (z.real, z.imag)]))
    return keep


# ----------------------------------------------------------------- jobs ---
JOBS = {}
JOB_LOCK = threading.Lock()


def start(q, be_factory):
    """Starts a simulation in a thread; returns its id at once."""
    if q.get("whole"):
        pts, axes = [None] * len(F.variants(dict(q["ms"], frame=dict(q["ms"]["frame"], cx=0, cy=0)))[0]), []
    else:
        pts, axes = build_points(q)
    jid = uuid.uuid4().hex[:10]
    job = dict(id=jid, state="running", done=0, total=len(pts), t0=time.time(), cancel=False, result=None, error=None)
    with JOB_LOCK:
        for k in [k for k, v in JOBS.items() if v["state"] != "running"][:-4]:
            JOBS.pop(k, None)
        JOBS[jid] = job

    def prog(n):
        job["done"] += n

    def work():
        try:
            be = be_factory()
            job["device"] = be.name
            if q.get("whole"):
                r = whole(q, be, prog, lambda: job["cancel"])
            else:
                r = solve_points(pts, q.get("orders", 121), be, prog, lambda: job["cancel"])
                if r is not None:
                    r = dict(points=r, axes=[dict(var=v, values=[float(x) for x in vals]) for v, vals in axes],
                             summary=_summary(q, pts))
            if r is None:
                job["state"] = "cancelled"
            else:
                job["result"], job["state"] = r, "done"
        except Exception as e:                       # shown in the interface
            import traceback
            traceback.print_exc()
            job["error"], job["state"] = str(e), "error"
        job["seconds"] = round(time.time() - job["t0"], 2)

    threading.Thread(target=work, daemon=True).start()
    return dict(id=jid, total=len(pts))


def status(jid, since_result=True):
    job = JOBS.get(jid)
    if not job:
        raise ValueError("simulation introuvable")
    out = {k: job.get(k) for k in ("id", "state", "done", "total", "error", "device", "seconds")}
    out["elapsed"] = round(time.time() - job["t0"], 2)
    if job["state"] == "done" and since_result:
        out["result"] = job["result"]
    return out


def cancel(jid):
    if jid in JOBS:
        JOBS[jid]["cancel"] = True
    return dict(ok=True)


def _summary(q, pts):
    ms, st, src = pts[0]
    cache = Cache(q.get("orders", 121))
    _, _, hm, _ = cache.lattice(ms["lattice"])
    nin, _, nout = _media(st, float(src["wl"]))
    return dict(orders=len(hm), n_in=round(float(nin.real), 5), n_out=round(float(nout.real), 5),
                fill=round(cache.conv(ms)[1], 4))


# --------------------------------------------------------- whole surface ---
def whole(q, be, progress=None, cancel=None):
    """Field of a whole metasurface with an optical function, each cell taken from a
    periodic simulation of its own (local periodic approximation), and the light it
    sends: far field, and for a focusing design the focal spot and the beam along z."""
    ms, st, src = q["ms"], q["stack"], dict(q["source"], theta=0, phi=0)
    f = F.active(ms)
    if not f:
        raise ValueError("cette métasurface n'a pas de fonction optique (étape 5)")
    if ms["lattice"].get("type") not in ("square", "rectangular", "hexagonal"):
        raise ValueError("vue d'ensemble : réseau carré, rectangulaire ou hexagonal seulement")
    _check(ms, st, src)
    wl = float(src["wl"])
    msc = dict(ms, frame=dict(ms["frame"], cx=0, cy=0, angle=0), lattice=dict(ms["lattice"], angle=0))
    cells, lut, info = F.variants(msc)
    pts = [(dict(msc, atoms=a), st, src) for a in cells]
    res = solve_points(pts, q.get("orders", 121), be, progress, cancel)
    if res is None:
        return None
    J = []
    for r in res:
        z = [o for o in r if o["side"] == "t" and o["m"] == 0 and o["n"] == 0]
        v = np.array(z[0]["J"]) if z else np.zeros(8)
        J.append((v[0::2] + 1j * v[1::2]).reshape(2, 2))
    J = np.array(J)
    blocks, count = D.placement(msc, [p for a in cells for p in D.unit_cell(dict(msc, atoms=a))])
    xy = D.sites_of(blocks)
    if not len(xy):
        raise ValueError("aucune cellule dans le cadre")
    a1, a2 = D.lattice_vectors(msc["lattice"])
    dx = a1[0] / 2 if msc["lattice"]["type"] == "hexagonal" else a1[0]
    dy = a2[1]
    ix = np.rint((xy[:, 0] - xy[:, 0].min()) / dx).astype(int)
    iy = np.rint((xy[:, 1] - xy[:, 1].min()) / dy).astype(int)
    nx, ny = ix.max() + 1, iy.max() + 1
    if nx * ny > 2048 * 2048:
        raise ValueError("métasurface trop grande pour la vue d'ensemble : 2048 × 2048 cellules au maximum")
    v = D.site_cells(msc, xy, lut, info["levels"])
    def pol(v, default):
        v = np.array(v or default, float)
        return v[0::2] + 1j * v[1::2] if len(v) == 4 else v.astype(complex)
    ein = pol(q.get("in_pol"), [1, 0, 0, 0])
    if not np.abs(ein).sum():
        raise ValueError("choisissez la polarisation incidente")
    ein = ein / np.linalg.norm(ein)
    eout = pol(q.get("out_pol"), [0, 0, 0, 0])
    Jv = J[v] @ ein                                               # (sites, 2) in (p, s) = (x, y)
    field = Jv @ np.conj(eout / np.linalg.norm(eout)) if np.abs(eout).sum() else None
    nout = float(_media(st, wl)[2].real)
    out = dict(cells=len(J), sites=int(len(xy)), dx=dx, dy=dy, nx=int(nx), ny=int(ny), n_out=nout, wl=wl,
               variants=[dict(T=float(np.sum(np.abs(j @ ein) ** 2)), phase=float(np.angle((j @ ein)[0] if field is None else (j @ ein) @ np.conj(eout)))) for j in J])
    comps = [field] if field is not None else [Jv[:, 0], Jv[:, 1]]
    E = [np.zeros((ny, nx), complex) for _ in comps]
    for e, c in zip(E, comps):
        e[iy, ix] = c
    cell_area = abs(a1[0] * a2[1] - a1[1] * a2[0])
    w = cell_area / (dx * dy)                                     # share of grid points that hold a site
    out["near"] = _img(E[0] if len(E) == 1 else np.hypot(np.abs(E[0]), np.abs(E[1])) * np.exp(1j * np.angle(E[0])), 360)
    # far field: plane-wave spectrum on direction sines (ux, uy)
    pad = int(min(4096, 1 << int(math.ceil(math.log2(max(nx, ny) * 2)))))
    A = [np.fft.fftshift(np.fft.fft2(e, s=(pad, pad))) for e in E]
    ux = np.fft.fftshift(np.fft.fftfreq(pad, dx)) * wl
    uy = np.fft.fftshift(np.fft.fftfreq(pad, dy)) * wl
    I = sum(np.abs(a) ** 2 for a in A)
    U2 = ux[None, :] ** 2 + uy[:, None] ** 2
    I = np.where(U2 <= nout ** 2, I, 0)
    tot = I.sum()
    p_in = len(xy)                                                # incident power, in cells
    p_out = float(sum(np.sum(np.abs(c) ** 2) for c in comps))
    out["far"] = _far(I, ux, uy, nout)
    out["power"] = dict(transmitted=p_out / p_in, sites=int(len(xy)))
    peak = np.unravel_index(np.argmax(I), I.shape)
    out["peak"] = dict(ux=float(ux[peak[1]]), uy=float(uy[peak[0]]),
                       share=float(I[max(0, peak[0] - 2):peak[0] + 3, max(0, peak[1] - 2):peak[1] + 3].sum() / tot) if tot else 0)
    fo = float(f.get("focal") or 0) if f["kind"] in ("lens", "vortex") else 0
    if fo > 0:
        out["focus"] = _focus(E, dx, dy, wl, nout, fo, p_in, w, ms)
    return out


def _img(Z, size):
    """Complex map shrunk to at most size points per side, for the screen."""
    import base64
    ny, nx = Z.shape
    k = max(1, int(math.ceil(max(nx, ny) / size)))
    if k > 1:
        Z = Z[: ny // k * k, : nx // k * k].reshape(ny // k, k, nx // k, k).mean((1, 3))
    a = np.abs(Z)
    m = a.max() or 1
    return dict(w=Z.shape[1], h=Z.shape[0], amp=base64.b64encode((a / m * 255).astype(np.uint8).tobytes()).decode(),
                phase=base64.b64encode(((np.angle(Z) % (2 * np.pi)) / (2 * np.pi) * 255).astype(np.uint8).tobytes()).decode())


def _far(I, ux, uy, nout, size=300):
    """Far-field intensity on a square of direction sines [-nout, nout], log-friendly."""
    import base64
    g = np.linspace(-nout, nout, size)
    ix = np.clip(np.searchsorted(ux, g), 0, len(ux) - 1)
    iy = np.clip(np.searchsorted(uy, g), 0, len(uy) - 1)
    # each display pixel takes the brightest grid point it covers, so thin orders stay visible
    edges_x = np.searchsorted(ux, np.linspace(-nout, nout, size + 1))
    edges_y = np.searchsorted(uy, np.linspace(-nout, nout, size + 1))
    rows = np.maximum.reduceat(I, np.clip(edges_y[:-1], 0, len(uy) - 1), axis=0) if len(uy) > size else I[iy]
    img = np.maximum.reduceat(rows, np.clip(edges_x[:-1], 0, len(ux) - 1), axis=1) if len(ux) > size else rows[:, ix]
    img = img * ((g >= ux.min()) & (g <= ux.max()))[None, :] * ((g >= uy.min()) & (g <= uy.max()))[:, None]
    m = img.max() or 1
    db = np.clip(10 * np.log10(np.maximum(img / m, 1e-12)), -60, 0)
    return dict(size=size, extent=nout, db=base64.b64encode(((db + 60) / 60 * 255).astype(np.uint8).tobytes()).decode())


def _focus(E, dx, dy, wl, n, fo, p_in, w, ms):
    """Angular-spectrum propagation: focal-plane spot and the x-z section of the beam."""
    ny, nx = E[0].shape
    pad = int(min(4096, 1 << int(math.ceil(math.log2(max(nx, ny) * 2)))))
    kx = 2 * np.pi * np.fft.fftfreq(pad, dx)
    ky = 2 * np.pi * np.fft.fftfreq(pad, dy)
    k = 2 * np.pi * n / wl
    kz = np.sqrt((k ** 2 - kx[None, :] ** 2 - ky[:, None] ** 2).astype(complex))
    prop = kz.imag < 1e-12
    A = [np.fft.fft2(e, s=(pad, pad)) * prop for e in E]
    # x-z section through the centre (y = frame centre)
    x0 = -(nx - 1) / 2 * dx
    zs = np.linspace(0.2 * fo, 1.8 * fo, 161)
    cols = []
    y_idx = int(round((ny - 1) / 2))
    eky = np.exp(1j * ky * y_idx * dy)
    for z in zs:
        P = np.exp(1j * kz * z)
        row = sum(np.abs(np.fft.ifft((a * P * eky[:, None]).sum(0) / pad)[:nx]) ** 2 for a in A)
        cols.append(row)
    XZ = np.array(cols)                                           # (z, x)
    zi = int(np.argmax(XZ[:, nx // 2 - 2: nx // 2 + 3].max(1)))
    zf = float(zs[zi])
    Pf = np.exp(1j * kz * zf)
    planes = [np.fft.ifft2(a * Pf)[:ny, :nx] for a in A]
    If = sum(np.abs(p) ** 2 for p in planes)
    cy, cx = np.unravel_index(np.argmax(If), If.shape)
    na = n * math.sin(math.atan(min(float(ms["frame"]["w"]), float(ms["frame"].get("h") or ms["frame"]["w"])) / 2 / fo))
    # exact (trigonometric) interpolation of the field on a fine grid around the spot
    half = max(3 * wl / (2 * max(na, 0.05)), 3 * max(dx, dy))
    g = np.linspace(-half, half, 121)
    xs, ys = cx * dx + g, cy * dy + g
    ex, ey = np.exp(1j * np.outer(xs, kx)), np.exp(1j * np.outer(ys, ky))
    spot = sum(np.abs(ey @ (a * Pf) @ ex.T / pad ** 2) ** 2 for a in A)            # (y, x)
    h = g[1] - g[0]
    line = spot[60]
    m = line.max()
    above = np.nonzero(line >= m / 2)[0]
    l, r = above[0], above[-1]
    xl = g[l] - h * (line[l] - m / 2) / (line[l] - line[l - 1]) if l > 0 else g[0]
    xr = g[r] + h * (line[r] - m / 2) / (line[r] - line[r + 1]) if r < len(g) - 1 else g[-1]
    fwhm = float(xr - xl)
    R3 = 1.5 * fwhm
    disk = g[None, :] ** 2 + g[:, None] ** 2 <= R3 ** 2
    eff = float(spot[disk].sum() * h * h / (dx * dy) * w / p_in)                 # focal power / incident power
    import base64
    def b(img):
        m = img.max() or 1
        return base64.b64encode((img / m * 255).astype(np.uint8).tobytes()).decode()
    xz = XZ[:, ::max(1, nx // 400)]
    return dict(z_focus=zf, fwhm=fwhm, limit=wl / (2 * na) if na else None, na=na, efficiency=eff,
                spot=dict(w=spot.shape[1], h=spot.shape[0], half=float(half), data=b(spot)),
                xz=dict(w=xz.shape[1], h=xz.shape[0], z0=float(zs[0]), z1=float(zs[-1]), x=float(nx * dx), data=b(xz)))
