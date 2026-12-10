"""
rcwa : rigorous coupled-wave analysis (Fourier modal method) of a metasurface unit cell.

Scattering-matrix formulation of R. C. Rumpf, "Improved formulation of scattering matrices
for semi-analytical methods that is consistent with convention", PIER B 35, 241 (2011).
The solver works internally with Rumpf's exp(+jwt) convention; every complex amplitude it
returns is converted to the physics convention exp(i(kz - wt)) used by phasefunc, so a
longer optical path gives a larger phase and a phase growing with x sends light to +x.

Stack, from the side the light comes from (the "incidence medium") to the exit medium:
    incidence medium | layer 1 | ... | layer N | exit medium
A layer is uniform (eps) or patterned (eps_fill around atoms of eps_atom).

Every quantity is computed for many points at once (wavelengths, angles, geometries),
on numpy (CPU) or PyTorch (CPU or CUDA GPU): the same code runs on both.
"""
from __future__ import annotations

import math
import os
from concurrent.futures import ThreadPoolExecutor

import numpy as np

TAU = 2 * math.pi


# ------------------------------------------------------------------ backends --
class Numpy:
    name = "cpu"

    def __init__(self, threads=None):
        self.threads = max(1, int(threads or os.cpu_count() or 1))
        self.budget = 1.5e9                              # bytes of temporaries per batch
        self.itemsize = 16

    def arr(self, a):
        return np.asarray(a, dtype=complex)

    def out(self, a):
        return np.asarray(a)

    eig = staticmethod(np.linalg.eig)
    solve = staticmethod(np.linalg.solve)
    inv = staticmethod(np.linalg.inv)
    exp, sqrt, conj = staticmethod(np.exp), staticmethod(np.sqrt), staticmethod(np.conj)
    where, abs = staticmethod(np.where), staticmethod(np.abs)

    def eye(self, n):
        return np.eye(n, dtype=complex)

    def cat(self, xs, axis):
        return np.concatenate(xs, axis)

    def zeros(self, shape):
        return np.zeros(shape, dtype=complex)


class Torch:
    """PyTorch backend. single=True computes in complex64: much faster on gaming GPUs,
    whose double precision runs at 1/64 of the single precision speed.

    On the GPU, the eigenvectors are computed by the processor: PyTorch has no GPU algorithm for
    non-Hermitian eigenproblems (it hands them one by one to the CPU anyway). Here every core does
    its share, in double precision, while the matrix products and solves run on the card."""

    def __init__(self, device="cuda", single=False, threads=None):
        import torch
        self.t = torch
        self.dev = torch.device(device)
        self.dt = torch.complex64 if single else torch.complex128
        self.name = "gpu" if self.dev.type == "cuda" else "torch-cpu"
        self.threads = 1
        self.itemsize = 8 if single else 16
        self.pool = None
        if self.dev.type == "cuda":
            self.pool = ThreadPoolExecutor(max(1, int(threads or os.cpu_count() or 1)))
            self.threads = 2                             # two batches: one on the card while the CPU finds the other's eigenvectors
            free, _ = torch.cuda.mem_get_info(self.dev)
            self.budget = 0.45 * free / self.threads
        else:
            self.budget = 1.5e9

    def arr(self, a):
        if isinstance(a, self.t.Tensor):
            return a.to(self.dev, self.dt)
        return self.t.as_tensor(np.asarray(a, dtype=np.complex64 if self.dt == self.t.complex64 else complex), device=self.dev)

    def out(self, a):
        return a.resolve_conj().cpu().numpy() if a.is_complex() else a.cpu().numpy()

    def eig(self, a):
        if self.pool is None:
            return self.t.linalg.eig(a)
        x = a.detach().to(self.t.complex128).cpu().numpy()
        flat = x.reshape(-1, *x.shape[-2:])
        parts = list(self.pool.map(np.linalg.eig, flat))
        w = np.stack([p[0] for p in parts]).reshape(x.shape[:-1])
        v = np.stack([p[1] for p in parts]).reshape(x.shape)
        return self.arr(w), self.arr(v)

    def solve(self, a, b):
        return self.t.linalg.solve(a, b)

    def inv(self, a):
        return self.t.linalg.inv(a)

    def exp(self, a):
        return self.t.exp(a)

    def sqrt(self, a):
        return self.t.sqrt(a)

    def conj(self, a):
        return self.t.conj(a).resolve_conj()

    def where(self, c, a, b):
        if not isinstance(b, self.t.Tensor):
            b = self.t.full_like(a, b)
        return self.t.where(c, a, b)

    def abs(self, a):
        return self.t.abs(a)

    def eye(self, n):
        return self.t.eye(n, dtype=self.dt, device=self.dev)

    def cat(self, xs, axis):
        return self.t.cat(xs, axis)

    def zeros(self, shape):
        return self.t.zeros(shape, dtype=self.dt, device=self.dev)


def devices():
    """What this computer can run on. Never raises."""
    out = dict(cpu=dict(ok=True, threads=os.cpu_count() or 1), torch=None, gpu=None)
    try:
        import torch
        out["torch"] = torch.__version__
        if torch.cuda.is_available():
            p = torch.cuda.get_device_properties(0)
            out["gpu"] = dict(name=p.name, memory_gb=round(p.total_memory / 2 ** 30, 1))
    except Exception as e:                               # not installed, or a broken install
        out["torch_error"] = type(e).__name__
    if not out["gpu"]:
        out["nvidia"] = _nvidia()
    return out


def _nvidia():
    """Name of an NVIDIA card seen by its driver, even without PyTorch (None if none)."""
    import shutil
    import subprocess
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"], capture_output=True,
                           text=True, timeout=4, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        name, mem = r.stdout.strip().splitlines()[0].rsplit(",", 1)
        return dict(name=name.strip(), memory_gb=round(float(mem) / 1024, 1))
    except Exception:
        return None


def backend(device="cpu", single=False, threads=None):
    """device: "cpu", "gpu" or "auto" (the GPU when PyTorch sees one)."""
    if device in ("gpu", "auto"):
        try:
            import torch
            if torch.cuda.is_available():
                return Torch("cuda", single, threads)
        except Exception:
            pass
        if device == "gpu":
            raise ValueError("GPU indisponible : installez le module GPU (Réglages, « Installer le module GPU ») "
                             "ou choisissez le processeur (CPU).")
    if device == "torch-cpu":
        return Torch("cpu", single)
    return Numpy(threads)


# ----------------------------------------------------------------- geometry --
def reciprocal(a1, a2):
    """b1, b2 with ai . bj = 2 pi delta_ij (1/um)."""
    L = np.array([[a1[0], a2[0]], [a1[1], a2[1]]], dtype=float)
    if abs(np.linalg.det(L)) < 1e-12:
        raise ValueError("réseau dégénéré : les deux vecteurs du réseau sont alignés")
    B = TAU * np.linalg.inv(L).T
    return B[:, 0], B[:, 1]


def harmonics(a1, a2, count):
    """About `count` Fourier orders (m, n), kept inside a circle of reciprocal space so
    that every lattice is truncated the same way in every direction."""
    b1, b2 = reciprocal(a1, a2)
    r = int(math.ceil(math.sqrt(count))) + 3
    m, n = np.meshgrid(np.arange(-r, r + 1), np.arange(-r, r + 1), indexing="ij")
    m, n = m.ravel(), n.ravel()
    g = np.hypot(m * b1[0] + n * b2[0], m * b1[1] + n * b2[1])
    order = np.lexsort((n, m, g))
    cut = g[order[min(count, len(g)) - 1]] * (1 + 1e-9)
    keep = order[g[order] <= cut]
    return np.stack([m[keep], n[keep]], 1)


def coverage(polys, a1, a2, N=256, sub=4):
    """Share of every pixel of the unit cell covered by the atoms, on an N x N grid in
    lattice coordinates (u along a1, v along a2): cov[v, u] in [0, 1]. Atoms that cross
    the cell edge wrap around. Exact along u, sub samples per pixel along v."""
    L = np.array([[a1[0], a2[0]], [a1[1], a2[1]]], dtype=float)
    Li = np.linalg.inv(L)
    cov = np.zeros((N, N))
    ys = (np.arange(N * sub) + 0.5) / (N * sub)
    pix = np.arange(N)
    for pts, holes in polys:
        rings = [np.asarray(p, float) @ Li.T for p in [pts] + list(holes or [])]
        allp = np.vstack(rings)
        lo, hi = allp.min(0), allp.max(0)
        one = np.zeros((N, N))
        for du in range(int(math.floor(-hi[0])) + 1, int(math.ceil(1 - lo[0]))):
            for dv in range(int(math.floor(-hi[1])) + 1, int(math.ceil(1 - lo[1]))):
                one += _raster([r + (du, dv) for r in rings], ys, N, pix, sub)
        cov += np.minimum(one, 1)
    return np.minimum(cov, 1)


def _raster(rings, ys, N, pix, sub):
    """Even-odd coverage of one polygon (outer ring + holes) on the unit square."""
    e0 = np.vstack(rings)
    e1 = np.vstack([np.roll(r, -1, 0) for r in rings])
    y0, y1 = e0[:, 1][None, :], e1[:, 1][None, :]
    Y = ys[:, None]
    hit = ((y0 <= Y) & (Y < y1)) | ((y1 <= Y) & (Y < y0))
    if not hit.any():
        return 0
    with np.errstate(divide="ignore", invalid="ignore"):
        x = e0[:, 0][None, :] + (Y - y0) * (e1[:, 0] - e0[:, 0])[None, :] / (y1 - y0)
    X = np.sort(np.where(hit, x, np.inf), axis=1)
    k = int(hit.sum(1).max())
    k += k % 2
    X = X[:, :k] * N
    xa, xb = X[:, 0::2], X[:, 1::2]
    xa, xb = np.where(np.isfinite(xa), xa, 0), np.where(np.isfinite(xb), xb, 0)
    c = np.clip(np.minimum(xb[:, :, None], pix + 1) - np.maximum(xa[:, :, None], pix), 0, 1).sum(1)
    return c.reshape(N, sub, N).mean(1)


def fourier(cov):
    """Fourier coefficients a[n, m] of the pixel map, with cov = sum a exp(+i G.r)."""
    N = cov.shape[0]
    f = np.fft.fftfreq(N) * N
    ph = np.exp(-1j * np.pi * f / N) * np.sinc(f / N)
    return np.fft.fft2(cov) / N ** 2 * ph[:, None] * ph[None, :]


def conv_matrix(a, hm):
    """Toeplitz matrix C[k, l] = a(m_k - m_l, n_k - n_l)."""
    N = a.shape[0]
    dm = hm[:, 0][:, None] - hm[:, 0][None, :]
    dn = hm[:, 1][:, None] - hm[:, 1][None, :]
    if np.abs(dm).max() >= N // 2 or np.abs(dn).max() >= N // 2:
        raise ValueError("grille trop grossière pour ce nombre d'ordres")
    return a[dn % N, dm % N]


# ------------------------------------------------------------------- solver --
def _bd(a, b, c, d):
    """Dense 2M x 2M matrix from four diagonal blocks given as (B, M) vectors."""
    def dg(v):
        return v[:, :, None] * E[None]
    E = _EYE[0]
    return _BE[0].cat([_BE[0].cat([dg(a), dg(b)], 2), _BE[0].cat([dg(c), dg(d)], 2)], 1)


_BE, _EYE = [None], [None]


def _star(A, B, I):
    """Redheffer star product A (x) B of two scattering matrices (S11, S12, S21, S22)."""
    be = _BE[0]
    a11, a12, a21, a22 = A
    b11, b12, b21, b22 = B
    D = be.solve((I - b11 @ a22).swapaxes(-1, -2), a12.swapaxes(-1, -2)).swapaxes(-1, -2)   # a12 (I - b11 a22)^-1
    F = be.solve((I - a22 @ b11).swapaxes(-1, -2), b21.swapaxes(-1, -2)).swapaxes(-1, -2)   # b21 (I - a22 b11)^-1
    return (a11 + D @ b11 @ a21, D @ b12, F @ a21, b22 + F @ a22 @ b12)


def _layer_S(be, W, V, lam, k0L, V0, I):
    Wi, Vi = be.inv(W), be.inv(V)
    A = Wi + Vi @ V0
    Bm = Wi - Vi @ V0
    X = be.exp(-lam * k0L[:, None])
    Ai = be.inv(A)
    XB = X[:, :, None] * Bm
    XBAi = XB @ Ai
    D = A - XBAi @ XB
    S11 = be.solve(D, XBAi @ (X[:, :, None] * A) - Bm)
    S12 = be.solve(D, X[:, :, None] * (A - Bm @ Ai @ Bm))
    return (S11, S12, S12, S11)


def _kz(be, eps, K2, sign=1):
    """Kz of the forward wave (exp(+jwt): Im Kz < 0, or Kz > 0 when lossless), times sign.
    The branch is chosen explicitly: a signed zero in the imaginary part must not decide it.
    Always in double precision (numpy): near a grazing order eps - K2 cancels, and single
    precision would lose every digit of Kz there."""
    kz = np.sqrt(np.asarray(eps, complex)[:, None] - K2)
    bad = (kz.imag > 1e-14) | ((np.abs(kz.imag) <= 1e-14) & (kz.real < 0))
    kz = sign * np.where(bad, -kz, kz)
    return be.arr(np.where(np.abs(kz) < 1e-9, kz + 1e-9, kz))


def solve(be, pts):
    """pts: dict of numpy arrays over B points (all lengths in um):
        k0 (B,)             2 pi / wavelength
        kx, ky (B,)         tangential wave vector of the incident wave / k0
        eps_in, eps_out     (B,) complex, physics convention (n + ik)^2
        G (M, 2)            reciprocal vectors of the kept orders (1/um)
        layers              list of dict(h=(B,), eps=(B,)) or dict(h, conv=(B, M, M))
                            conv: Fourier matrix of eps, physics convention
    Returns numpy arrays: r, t (B, 2 inputs [p, s], 3, M) complex field of every order
    for a unit incident field, Kz_in (B, M) (negative), Kz_out (B, M), Kx, Ky (B, M)."""
    _BE[0] = be
    B = len(pts["k0"])
    G = np.asarray(pts["G"], float)
    M = len(G)
    k0 = np.asarray(pts["k0"], float)
    Kxn = pts["kx"][:, None] - G[None, :, 0] / k0[:, None]
    Kyn = pts["ky"][:, None] - G[None, :, 1] / k0[:, None]
    K2 = Kxn * Kxn + Kyn * Kyn
    Kx, Ky = be.arr(Kxn), be.arr(Kyn)
    _EYE[0] = be.eye(M)
    I = be.eye(2 * M)
    # gap medium (zero thickness, W0 = I): any medium gives the same answer. A complex permittivity
    # keeps every order away from cut-off; with vacuum, an order grazing in vacuum (wavelength =
    # pitch at normal incidence) made V0 exactly singular.
    EG = 1 + 1j
    Kz0 = _kz(be, np.full(B, EG), K2)
    l0 = 1j * Kz0
    V0 = _bd(Kx * Ky / l0, (EG - Kx * Kx) / l0, (Ky * Ky - EG) / l0, -Kx * Ky / l0)

    def Vh(eps, lam):                                  # homogeneous medium, W = I
        e = eps[:, None]
        return _bd(Kx * Ky / lam, (e - Kx * Kx) / lam, (Ky * Ky - e) / lam, -Kx * Ky / lam)

    e_in, e_out = be.arr(np.conj(pts["eps_in"])), be.arr(np.conj(pts["eps_out"]))
    Kz_in = _kz(be, np.conj(pts["eps_in"]), K2, -1)
    Kz_out = _kz(be, np.conj(pts["eps_out"]), K2)
    # incidence region
    Vr = Vh(e_in, -1j * Kz_in)
    A, Bm = I + be.solve(V0, Vr), I - be.solve(V0, Vr)
    Ai = be.inv(A)
    S = (-Ai @ Bm, 2 * Ai, 0.5 * (A - Bm @ Ai @ Bm), Bm @ Ai)
    for L in pts["layers"]:
        h = np.asarray(L["h"], float) * k0
        if "conv" in L:
            Ec = be.arr(np.conj(L["conv"]))
            Ei = be.inv(Ec)
            KxE, KyE = Kx[:, :, None] * Ei, Ky[:, :, None] * Ei
            E = _EYE[0][None]
            P = be.cat([be.cat([KxE * Ky[:, None, :], E - KxE * Kx[:, None, :]], 2),
                        be.cat([KyE * Ky[:, None, :] - E, -KyE * Kx[:, None, :]], 2)], 1)
            dKxKy, dKx2, dKy2 = (v[:, :, None] * E for v in (Kx * Ky, Kx * Kx, Ky * Ky))
            Q = be.cat([be.cat([dKxKy, Ec - dKx2], 2), be.cat([dKy2 - Ec, -dKxKy], 2)], 1)
            lam2, W = be.eig(P @ Q)
            lam = be.sqrt(lam2)
            flip = (lam.real < 1e-12 * (be.abs(lam) + 1)) & (lam.imag < 0)
            lam = be.where(flip, -lam, lam)
            V = (Q @ W) / lam[:, None, :]
        else:
            kz = _kz(be, np.conj(L["eps"]), K2)
            e = be.arr(np.conj(L["eps"]))
            lam = be.cat([1j * kz, 1j * kz], 1)
            W = I.expand(B, -1, -1) if hasattr(I, "expand") else np.broadcast_to(I, (B, 2 * M, 2 * M))
            V = Vh(e, 1j * kz)
        S = _star(S, _layer_S(be, W, V, lam, be.arr(h), V0, I), I)
    # exit region
    Vt = Vh(e_out, 1j * Kz_out)
    A, Bm = I + be.solve(V0, Vt), I - be.solve(V0, Vt)
    Ai = be.inv(A)
    S = _star(S, (Bm @ Ai, 0.5 * (A - Bm @ Ai @ Bm), 2 * Ai, -Ai @ Bm), I)
    # sources: unit p and s waves in the zero order
    kx0, ky0 = np.asarray(pts["kx"], float), np.asarray(pts["ky"], float)
    kz0 = np.sqrt(np.conj(pts["eps_in"]).real - kx0 ** 2 - ky0 ** 2 + 0j).real
    s_vec, p_vec = pol_vectors(kx0, ky0, kz0)
    z = int(np.argmin(np.hypot(G[:, 0], G[:, 1])))
    src = np.zeros((B, 2 * M, 2), complex)
    for j, v in enumerate((p_vec, s_vec)):
        src[:, z, j], src[:, M + z, j] = v[:, 0], v[:, 1]
    src = be.arr(src)
    cr, ct = S[0] @ src, S[2] @ src
    out = {}
    for name, c, kz in (("r", cr, Kz_in), ("t", ct, Kz_out)):
        ex, ey = c[:, :M, :], c[:, M:, :]
        ez = -(Kx[:, :, None] * ex + Ky[:, :, None] * ey) / kz[:, :, None]
        f = np.stack([be.out(ex), be.out(ey), be.out(ez)], 1)          # (B, 3, M, 2)
        out[name] = np.conj(np.transpose(f, (0, 3, 1, 2)))             # physics convention
    out.update(Kz_in=np.conj(be.out(Kz_in)), Kz_out=np.conj(be.out(Kz_out)), Kx=be.out(Kx).real, Ky=be.out(Ky).real,
               kz_inc=kz0, zero=z)
    return out


def pol_vectors(kx, ky, kz):
    """Unit s (TE) and p (TM) vectors of plane waves of direction (kx, ky, kz):
    s = (-sin phi, cos phi, 0), p = s x k. At normal incidence with phi = 0, p = x, s = y."""
    kx, ky, kz = (np.asarray(v, float) for v in (kx, ky, kz))
    kt = np.hypot(kx, ky)
    c = np.where(kt > 1e-12, kx / np.where(kt > 1e-12, kt, 1), 1.0)
    s_ = np.where(kt > 1e-12, ky / np.where(kt > 1e-12, kt, 1), 0.0)
    s = np.stack([-s_, c, np.zeros_like(c)], -1)
    k = np.stack([kx, ky, kz], -1)
    k = k / np.linalg.norm(k, axis=-1, keepdims=True)
    return s, np.cross(s, k)


def run(be, pts, progress=None, cancel=None):
    """solve() over many points, in batches that fit in memory; on the CPU, batches run
    on several threads (LAPACK releases the GIL)."""
    B = len(pts["k0"])
    M = len(pts["G"])
    per = be.itemsize * (2 * M) ** 2 * (30 + 6 * len(pts["layers"]))
    size = int(max(1, min(B, be.budget // per)))
    if be.threads > 1:
        size = max(1, min(size, math.ceil(B / be.threads)))
    chunks = [np.arange(i, min(B, i + size)) for i in range(0, B, size)]

    def part(ix):
        if cancel and cancel():
            return None
        sub = {k: (v[ix] if isinstance(v, np.ndarray) and v.ndim and v.shape[0] == B and k != "G" else v)
               for k, v in pts.items() if k != "layers"}
        sub["layers"] = [{k: np.asarray(v)[ix] for k, v in L.items()} for L in pts["layers"]]
        r = solve(be, sub)
        if progress:
            progress(len(ix))
        return r

    if be.threads > 1 and len(chunks) > 1:
        with ThreadPoolExecutor(be.threads) as ex:
            parts = list(ex.map(part, chunks))
    else:
        parts = [part(c) for c in chunks]
    if any(p is None for p in parts):
        return None
    out = {k: np.concatenate([p[k] for p in parts]) for k in ("r", "t", "Kz_in", "Kz_out", "Kx", "Ky", "kz_inc")}
    out["zero"] = parts[0]["zero"]
    return out
