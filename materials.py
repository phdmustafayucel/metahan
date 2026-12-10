"""
materials : refractive index n + ik of the materials offered for simulations.

Built-in materials use published dispersion formulas (wavelength in um), valid only inside
their range. Metals, amorphous silicon and ALD films depend strongly on the deposition: the
amorphous silicon offered is a typical film (Tauc-Lorentz fit); for your own films use measured
data (ellipsometry), imported as a table wavelength / n / k, or a constant index.

A material in a simulation request is one of
    {"id": "SiO2"}                                     built-in
    {"n": 2.4, "k": 0}                                 constant
    {"name": "...", "table": [[wl_nm, n, k], ...]}     measured (linear interpolation)
"""
from __future__ import annotations

import numpy as np


def _sellmeier(B, C, lo, hi):
    def f(wl):
        w2 = wl * wl
        return np.sqrt(1 + sum(b * w2 / (w2 - c * c) for b, c in zip(B, C)) + 0j)
    return f, lo, hi


def _tauc_lorentz(A, E0, C, Eg, einf, lo, hi):
    """Tauc-Lorentz model (Jellison & Modine 1996): eps2 in closed form, eps1 by Kramers-Kronig,
    tabulated once on a photon-energy grid (eV) then interpolated."""
    def e2(E):
        E = np.asarray(E, float)
        out = np.zeros_like(E)
        m = E > Eg
        x = E[m]
        out[m] = A * E0 * C * (x - Eg) ** 2 / ((x * x - E0 * E0) ** 2 + C * C * x * x) / x
        return out

    table = {}

    def build():
        E = np.linspace(1.2398 / hi * 0.98, 1.2398 / lo * 1.02, 700)
        xi = Eg + np.expm1(np.linspace(0, np.log(400), 40001))
        f = xi * e2(xi)
        fe = E * e2(E)
        e1 = np.empty_like(E)
        for i, e in enumerate(E):
            d = xi * xi - e * e
            with np.errstate(divide="ignore", invalid="ignore"):
                g = np.where(np.abs(d) > 1e-12, (f - fe[i]) / d, 0.0)
            pv = np.trapezoid(g, xi) if hasattr(np, "trapezoid") else np.trapz(g, xi)
            if abs(Eg - e) > 1e-9:
                pv += fe[i] * np.log((Eg + e) / abs(Eg - e)) / (2 * e)
            e1[i] = einf + 2 / np.pi * pv
        table.update(E=E, eps=e1 + 1j * e2(E))

    def f(wl):
        if not table:
            build()
        E = 1.239842 / wl
        eps = np.interp(E, table["E"], table["eps"].real) + 1j * np.interp(E, table["E"], table["eps"].imag)
        n = np.sqrt(eps)
        return np.where(n.imag < 0, np.conj(n), n)
    return f, lo, hi


BUILTIN = {
    "air": ("Air", "n = 1", (lambda wl: np.ones_like(wl) + 0j, 0.0, 1e9)),
    "water": ("Eau (n = 1,333)", "valeur constante, visible", (lambda wl: np.full_like(wl, 1.333) + 0j, 0.0, 1e9)),
    "SiO2": ("SiO₂ (silice fondue)", "Malitson 1965, 0,21–6,7 µm",
             _sellmeier((0.6961663, 0.4079426, 0.8974794), (0.0684043, 0.1162414, 9.896161), 0.21, 6.7)),
    "Si3N4": ("Si₃N₄ (LPCVD)", "Luke et al. 2015, 0,31–5,5 µm",
              _sellmeier((3.0249, 40314), (0.1353406, 1239.842), 0.31, 5.5)),
    "TiO2": ("TiO₂ rutile (indice ordinaire)", "DeVore 1951, 0,43–1,53 µm ; le TiO₂ ALD est plus bas (≈ 2,3–2,4)",
             (lambda wl: np.sqrt(5.913 + 0.2441 / (wl * wl - 0.0803) + 0j), 0.43, 1.53)),
    "Al2O3": ("Al₂O₃ saphir (indice ordinaire)", "Malitson 1962, 0,2–5 µm",
              _sellmeier((1.4313493, 0.65054713, 5.3414021), (0.0726631, 0.1193242, 18.028251), 0.2, 5.0)),
    "Si": ("Si cristallin", "Li 1980, 1,36–11 µm (absorbant en dessous : importez des mesures)",
           (lambda wl: np.sqrt(11.6858 + 0.939816 / (wl * wl) + 0.00810461 * 1.1071 ** 2 / (wl * wl - 1.1071 ** 2) + 0j),
            1.36, 11.0)),
    "aSi": ("Si amorphe (a-Si)", "Tauc-Lorentz, Jellison et Modine 1996, 0,25–2,5 µm ; dépend du dépôt : mesurez-le si possible",
            _tauc_lorentz(122.0, 3.45, 2.54, 1.20, 1.15, 0.25, 2.5)),
    "PMMA": ("PMMA", "Sultanova et al. 2009, 0,44–1,05 µm",
             _sellmeier((1.1819,), (0.011313 ** 0.5,), 0.437, 1.052)),
}


def catalogue():
    return [dict(id=k, name=v[0], source=v[1], range_nm=[round(v[2][1] * 1000), round(min(v[2][2], 1e6) * 1000)])
            for k, v in BUILTIN.items()]


def label(m):
    if not m:
        return "?"
    if m.get("id"):
        return BUILTIN[m["id"]][0] if m["id"] in BUILTIN else m["id"]
    if m.get("table"):
        return m.get("name") or "mesures"
    return f"n = {float(m.get('n', 1)):g}" + (f" + {float(m.get('k', 0)):g}i" if float(m.get("k", 0) or 0) else "")


def index(m, wl_um):
    """Complex index n + ik at the wavelengths wl_um (array)."""
    wl = np.atleast_1d(np.asarray(wl_um, float))
    if not m:
        raise ValueError("matériau manquant")
    if m.get("id"):
        if m["id"] not in BUILTIN:
            raise ValueError(f"matériau inconnu : {m['id']}")
        name, _, (f, lo, hi) = BUILTIN[m["id"]]
        if wl.min() < lo - 1e-9 or wl.max() > hi + 1e-9:
            raise ValueError(f"{name} : formule valable de {lo * 1000:.0f} à {hi * 1000:.0f} nm seulement ; "
                             f"importez des mesures pour cette longueur d'onde")
        return f(wl)
    if m.get("table"):
        t = np.asarray(m["table"], float)
        t = t[np.argsort(t[:, 0])]
        x = t[:, 0] / 1000 if t[:, 0].max() > 50 else t[:, 0]          # nm or um
        if wl.min() < x.min() - 1e-9 or wl.max() > x.max() + 1e-9:
            raise ValueError(f"{label(m)} : mesures de {x.min() * 1000:.0f} à {x.max() * 1000:.0f} nm seulement")
        k = np.interp(wl, x, t[:, 2]) if t.shape[1] > 2 else 0 * wl
        return np.interp(wl, x, t[:, 1]) + 1j * k
    n = float(m.get("n", 0) or 0)
    if n <= 0:
        raise ValueError("indice de réfraction manquant ou nul")
    return np.full(wl.shape, n + 1j * float(m.get("k", 0) or 0))
