#!/usr/bin/env python3
"""
gpfgen_app : local graphical interface for gpfgen.

    python gpfgen_app.py            # opens http://127.0.0.1:8765 in the browser

Everything runs on this computer (the server only listens on 127.0.0.1).
Needs gpfgen.py and gpfgen_ui.html in the same folder.
"""
import json
import hmac
import math
import os
import secrets
import sys
import tempfile
import threading
import time
import traceback
import webbrowser

# The simulations solve many small matrices on several threads: one BLAS thread each is
# 2 to 30 times faster than letting BLAS spread every small product over all the cores.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import numpy as np

HERE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import gpfgen as G  # noqa: E402
import gdsdesign as D  # noqa: E402
import gpupack  # noqa: E402

gpupack.activate()          # the optional GPU module (PyTorch CUDA), if the user installed it

LIB_PATH = os.path.join(os.path.expanduser("~"), ".gpfgen", "library.json")


def library_load():
    try:
        with open(LIB_PATH) as fh:
            lib = json.load(fh)
        return dict(atoms=lib.get("atoms", []), metasurfaces=lib.get("metasurfaces", []))
    except Exception:
        return dict(atoms=[], metasurfaces=[])


def library_save(lib):
    os.makedirs(os.path.dirname(LIB_PATH), exist_ok=True)
    tmp = LIB_PATH + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(lib, fh, indent=1)
    os.replace(tmp, LIB_PATH)
    return lib


AUTO_PATH = os.path.join(os.path.dirname(LIB_PATH), "autosave.json")
AUTO = {"seq": 0.0, "kept": False}
AUTO_LOCK = threading.Lock()


SET_PATH = os.path.join(os.path.dirname(LIB_PATH), "settings.json")


SETTINGS = {"lang": "en", "device": None, "gpu_single": True, "threads": 0, "orders": 121}
SET_LOCK = threading.Lock()


def settings():
    """Preferences: language, where the simulations run (None until the user is asked), ..."""
    out = dict(SETTINGS)
    try:
        with open(SET_PATH, encoding="utf-8") as fh:
            out.update({k: v for k, v in json.load(fh).items() if k in SETTINGS})
    except Exception:
        pass
    return out


def set_settings(q):
    with SET_LOCK:
        cur = settings()
        if "lang" in q:
            cur["lang"] = "fr" if q["lang"] == "fr" else "en"
        if "device" in q:
            cur["device"] = q["device"] if q["device"] in ("cpu", "gpu", "auto") else None
        if "gpu_single" in q:
            cur["gpu_single"] = bool(q["gpu_single"])
        if "threads" in q:
            cur["threads"] = int(max(0, min(256, int(q["threads"] or 0))))
        if "orders" in q:
            cur["orders"] = int(max(9, min(1500, int(q["orders"]))))
        os.makedirs(os.path.dirname(SET_PATH), exist_ok=True)
        with open(SET_PATH, "w", encoding="utf-8") as fh:
            json.dump(cur, fh, indent=1)
    return cur


def language():
    """Language of the interface: English unless French was chosen."""
    return "fr" if settings().get("lang") == "fr" else "en"


DEVICES = {}


def devices():
    """What this computer offers for the simulations (PyTorch is slow to import: once)."""
    if not DEVICES:
        import rcwa
        DEVICES.update(rcwa.devices())
    return DEVICES


def gpu_done():
    """After the GPU module is installed: load it, and run the simulations on the card it sees."""
    gpupack.activate()
    DEVICES.clear()
    gpu = devices().get("gpu")
    gpupack._set(gpu=gpu, torch_error=DEVICES.get("torch_error"))
    if gpu:
        set_settings(dict(device="gpu"))


def sim_backend():
    import rcwa
    st = settings()
    return rcwa.backend(st.get("device") or "cpu", st.get("gpu_single", True), st.get("threads") or None)


MAT_PATH = os.path.join(os.path.dirname(LIB_PATH), "materials.json")


def materials_load():
    import materials
    try:
        with open(MAT_PATH, encoding="utf-8") as fh:
            mine = json.load(fh)
    except Exception:
        mine = []
    return dict(builtin=materials.catalogue(), mine=mine)


def materials_save(mine):
    os.makedirs(os.path.dirname(MAT_PATH), exist_ok=True)
    with open(MAT_PATH + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(mine, fh, indent=1)
    os.replace(MAT_PATH + ".tmp", MAT_PATH)
    return materials_load()


def autosave_load():
    try:
        with open(AUTO_PATH, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def autosave(q):
    """Keep the current drawing on disk (q: time in ms, project). The drawing of
    the previous session is kept once per start as autosave_precedent.json."""
    with AUTO_LOCK:
        if q["time"] < AUTO["seq"]:                  # an older request that arrived late
            return dict(ok=True)
        os.makedirs(os.path.dirname(AUTO_PATH), exist_ok=True)
        if not AUTO["kept"] and os.path.exists(AUTO_PATH):
            os.replace(AUTO_PATH, os.path.join(os.path.dirname(AUTO_PATH), "autosave_precedent.json"))
        AUTO["kept"] = True
        tmp = AUTO_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(dict(time=q["time"], project=q["project"]), fh)
        os.replace(tmp, AUTO_PATH)
        AUTO["seq"] = q["time"]
    return dict(ok=True)


SIMS_PATH = os.path.join(os.path.dirname(LIB_PATH), "simulations.json")
SIMS = {"seq": 0.0}


def about():
    """Version and the third-party software carried by the program (third_party.json, from make_licenses.py)."""
    import materials
    with open(os.path.join(HERE, "third_party.json"), encoding="utf-8") as fh:
        tp = json.load(fh)
    return dict(version=G.__version__, python=sys.version.split()[0], **tp,
                materials=[dict(name=v[0], source=v[1]) for k, v in materials.BUILTIN.items() if k not in ("air", "water")])


def simruns_load():
    """Simulation results of the current project (kept apart from the drawing: they can be large)."""
    try:
        with open(SIMS_PATH, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {"time": 0, "runs": []}


def simruns_save(q):
    with AUTO_LOCK:
        if q["time"] < SIMS["seq"]:
            return dict(ok=True)
        os.makedirs(os.path.dirname(SIMS_PATH), exist_ok=True)
        tmp = SIMS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(dict(time=q["time"], runs=q.get("runs") or []), fh, separators=(",", ":"))
        os.replace(tmp, SIMS_PATH)
        SIMS["seq"] = q["time"]
    return dict(ok=True)


TMP = tempfile.mkdtemp(prefix="gpfgen_")

# Access control. The server listens on 127.0.0.1, but any web page open in the browser
# can still send requests there. Every POST must therefore carry this token, which only
# the page served by this server knows (header X-MetaHAN-Token, or ?t= for sendBeacon).
# Host and Origin are checked too, against DNS rebinding and cross-site requests.
TOKEN = secrets.token_urlsafe(32)
MAX_BODY = 2 * 1024 ** 3   # largest accepted upload (a GDS of a whole wafer can be large)

STATE ={"gds": None, "gpf": None, "name": "pattern", "view": None}
LOCK = threading.Lock()
MAX_POLY = 12000          # polygons sent with full outlines
MAX_BOX = 150000          # beyond MAX_POLY, shapes are sent as boxes
MAX_VIEW = 400000         # shapes decoded from a file opened for inspection


# ---------------------------------------------------------------- sources --
def lattice_pattern(q):
    """Meta-atom lattice. Lengths in nm in the request."""
    a, b, pitch = q["a"] / 1000, q["b"] / 1000, q["pitch"] / 1000
    nx, ny = int(q["nx"]), int(q["ny"])
    kind, rule = q.get("atom", "ellipse"), q.get("rotation", "fixed")
    uniform = rule == "fixed" and not q.get("circular") and not q.get("rim")
    if not uniform and nx * ny > 250000:
        raise ValueError("Au-delà de 250 000 méta-atomes, le réseau doit être uniforme : "
                         "angle fixe, ouverture carrée, pas de surdose au bord.")
    d, rel = q.get("spacing", 0) / 1000, q.get("rel_angle", 0)
    X, Y = max(nx * pitch / 2, 1e-9), max(ny * pitch / 2, 1e-9)
    R = min(X, Y)
    rim = q.get("rim", 0) / 100
    pat = G.Pattern()

    def atom(target, x, y, ang, dose):
        if kind == "ellipse":
            target.ellipse(x, y, a, b, ang, dose)
        elif kind == "cross":
            target.merged_ellipses([(x, y, a, b, ang), (x, y, a, b, ang + 90)], dose)
        else:                                             # merged dimer
            c, s = math.cos(math.radians(ang)), math.sin(math.radians(ang))
            target.merged_ellipses([(x - d / 2 * c, y - d / 2 * s, a, b, ang),
                                    (x + d / 2 * c, y + d / 2 * s, a, b, ang + rel)], dose)

    if uniform:                      # identical meta-atoms: one unit cell, repeated
        cell = G.Pattern()
        atom(cell, 0.0, 0.0, q.get("angle", 0), 1.0)
        pat.add_array(cell, (-(nx - 1) / 2 * pitch, -(ny - 1) / 2 * pitch), (pitch, pitch), (nx, ny))
        return pat
    for j in range(ny):
        y = (j - (ny - 1) / 2) * pitch
        for i in range(nx):
            x = (i - (nx - 1) / 2) * pitch
            r = math.hypot(x, y)
            if q.get("circular") and r > R:
                continue
            if rule == "gradient":
                ang = q.get("angle", 0) + q.get("gradient", 0) * i
            elif rule == "lens":
                lam, f = q.get("wavelength", 633) / 1000, q.get("focal", 100)
                ang = q.get("angle", 0) - math.degrees(
                    math.pi / lam * (math.sqrt(r * r + f * f) - f))
            else:
                ang = q.get("angle", 0)
            edge = r / R if q.get("circular") else max(abs(x) / X, abs(y) / Y)
            dose = 1 + rim if rim and edge > 0.9 else 1.0
            atom(pat, x, y, ang, dose)
    return pat


def gds_summary(path):
    """Cells, layers and polygon counts, without expanding arrays."""
    import gdstk
    lib = gdstk.read_oas(path) if path.lower().endswith(".oas") else gdstk.read_gds(path)
    tops = [c.name for c in lib.top_level()]
    memo = {}

    def count(cell):
        if cell.name in memo:
            return memo[cell.name]
        c = {}
        for p in cell.polygons:
            c[(p.layer, p.datatype)] = c.get((p.layer, p.datatype), 0) + 1
        for p in cell.paths:
            for l, d in zip(p.layers, p.datatypes):
                c[(l, d)] = c.get((l, d), 0) + 1
        for ref in cell.references:
            if not isinstance(ref.cell, gdstk.Cell):
                continue
            mult = max(1, ref.repetition.size)
            for k, v in count(ref.cell).items():
                c[k] = c.get(k, 0) + v * mult
        memo[cell.name] = c
        return c

    cells = {}
    scale = lib.unit / 1e-6
    for name in tops:
        cell = next(c for c in lib.cells if c.name == name)
        bb = cell.bounding_box()
        cells[name] = dict(
            layers=[dict(layer=k[0], datatype=k[1], count=v) for k, v in sorted(count(cell).items())],
            size_um=[(bb[1][0] - bb[0][0]) * scale, (bb[1][1] - bb[0][1]) * scale] if bb else [0, 0])
    return dict(cells=cells, tops=tops)


# ------------------------------------------------------------------ view ---
def _geom(p):
    q = np.roll(p, -1, axis=0)
    area = abs(np.sum(p[:, 0] * q[:, 1] - q[:, 0] * p[:, 1])) / 2
    per = np.sum(np.hypot(*(q - p).T))
    return area, (2 * area / per if per > 0 else np.inf)


def load_view(path):
    """Decode a GPF and prepare arrays for the viewer. Repeated shapes stay
    compact: their instances are generated only for the part on screen."""
    g = G.read_gpf(path, max_shapes=MAX_VIEW)
    h = g["header"]
    singles = [sh for sh in g["shapes"] if not sh.get("rep")]
    reps = []
    for sh in g["shapes"]:
        r = sh.get("rep")
        if r and r[1] == 0 and r[3] == 0:
            reps.append(sh)
        elif r:                                    # skewed lattice: expand
            singles += G.expand([sh])
    n = len(singles)
    bbox = np.zeros((n, 4))
    dose = np.zeros(n)
    area = np.zeros(n)
    width = np.full(n, np.inf)
    defl = np.zeros(n, dtype=np.int64)
    polys = []
    prev, d = None, -1
    for k, sh in enumerate(singles):
        p = np.asarray(sh["pts"])
        polys.append(p)
        bbox[k] = (p[:, 0].min(), p[:, 1].min(), p[:, 0].max(), p[:, 1].max())
        dose[k] = sh["dose"]
        area[k], width[k] = _geom(p)
        key = (sh["field"], sh["main"])
        if key != prev:
            d += 1
            prev = key
        defl[k] = d
    arrs, start = [], n
    dose_area = {}
    for dv in set(np.round(dose, 6).tolist()):
        dose_area[dv] = float(area[np.isclose(dose, dv)].sum())
    bounds = [bbox[:, 0].min(), bbox[:, 1].min(), bbox[:, 2].max(), bbox[:, 3].max()] if n else \
        [np.inf, np.inf, -np.inf, -np.inf]
    thinnest = width.min() if n else np.inf
    for sh in reps:
        p = np.asarray(sh["pts"])
        ax, _, n1, _, by, n2 = sh["rep"]
        ar, w = _geom(p)
        b = (p[:, 0].min(), p[:, 1].min(), p[:, 0].max(), p[:, 1].max())
        arrs.append(dict(pts=p, b=b, dose=float(sh["dose"]), ax=ax or 1.0, n1=n1, by=by or 1.0,
                         n2=n2, start=start))
        start += n1 * n2
        dv = round(float(sh["dose"]), 6)
        dose_area[dv] = dose_area.get(dv, 0.0) + ar * n1 * n2
        thinnest = min(thinnest, w)
        bounds = [min(bounds[0], b[0]), min(bounds[1], b[1]),
                  max(bounds[2], b[2] + (n1 - 1) * ax), max(bounds[3], b[3] + (n2 - 1) * by)]
    total = start
    fw = h["MainFieldSizeX"] * h["MainFieldResolutionX"] * max(1, h["ResolutionX"])
    fh = h["MainFieldSizeY"] * h["MainFieldResolutionY"] * max(1, h["ResolutionY"])
    doses = sorted(dose_area)
    meta = dict(
        name=g["user"]["PatternName"], converter=g["user"]["ConverterName"],
        version=h["Version"], shapes=total,
        fields=[dict(x=f["x"], y=f["y"]) for f in g["fields"]],
        field_size=[fw, fh],
        bss_nm=h["BeamStepSizeX"] * h["SubFieldResolutionX"] * 1000,
        lsb_nm=h["MainFieldResolutionX"] * 1000,
        subfield_um=h["SubFieldSizeX"] * h["SubFieldResolutionX"],
        kv=h["HighTension"] / 1e6,
        bounds=[float(v) for v in bounds] if total else [-1, -1, 1, 1],
        deflections=int(d + 1 + (total - n)), doses=doses,
        dose_area=[[dv, dose_area[dv]] for dv in doses],
        thinnest_nm=float(thinnest * 1000) if total else 0,
        file_size=os.path.getsize(path),
        repeated=dict(groups=len(arrs), instances=total - n) if arrs else None,
        counts={k: v for k, v in g["counts"].items()},
        undecoded=g["counts"].get("not_decoded", 0),
        truncated=bool(g["counts"].get("truncated")),
        kinds={k[6:]: v for k, v in g["counts"].items() if k.startswith("shape_")},
        zipped=bool(h["LargestZipBlockSize"]),
    )
    return dict(polys=polys, bbox=bbox, dose=dose, defl=defl, arrs=arrs, meta=meta)


def shapes_in(view, x0, y0, x1, y1):
    b = view["bbox"]
    idx = np.nonzero((b[:, 2] >= x0) & (b[:, 0] <= x1) & (b[:, 3] >= y0) & (b[:, 1] <= y1))[0]
    wins = []
    total = len(idx)
    for a in view["arrs"]:
        i0 = max(0, int(math.ceil((x0 - a["b"][2]) / a["ax"])))
        i1 = min(a["n1"] - 1, int(math.floor((x1 - a["b"][0]) / a["ax"])))
        j0 = max(0, int(math.ceil((y0 - a["b"][3]) / a["by"])))
        j1 = min(a["n2"] - 1, int(math.floor((y1 - a["b"][1]) / a["by"])))
        if i1 >= i0 and j1 >= j0:
            wins.append((a, i0, i1, j0, j1))
            total += (i1 - i0 + 1) * (j1 - j0 + 1)
    order, dose, defl = [], [], []
    if total <= MAX_POLY:
        pts = []
        for k in idx:
            order.append(int(k)); dose.append(float(view["dose"][k])); defl.append(int(view["defl"][k]))
            pts.append(np.round(view["polys"][k], 5).ravel().tolist())
        for a, i0, i1, j0, j1 in wins:
            for j in range(j0, j1 + 1):
                for i in range(i0, i1 + 1):
                    o = a["start"] + j * a["n1"] + i
                    order.append(o); dose.append(a["dose"]); defl.append(o)
                    pts.append(np.round(a["pts"] + (i * a["ax"], j * a["by"]), 5).ravel().tolist())
        srt = np.argsort(order, kind="stable").tolist()
        return dict(mode="poly", total=total, order=[order[k] for k in srt],
                    dose=[round(dose[k], 4) for k in srt], defl=[defl[k] for k in srt],
                    pts=[pts[k] for k in srt])
    # boxes; when there are too many, one box stands for a tile of several sites
    if len(idx) > MAX_BOX // 2:
        idx = idx[::int(math.ceil(len(idx) / (MAX_BOX // 2)))]
    boxes = [b[idx]]
    order.append(idx.astype(np.int64)); dose.append(view["dose"][idx]); defl.append(view["defl"][idx])
    budget = max(200, (MAX_BOX // 2) // max(1, len(wins)))
    tiled = False
    for a, i0, i1, j0, j1 in wins:
        cnt = (i1 - i0 + 1) * (j1 - j0 + 1)
        st = max(1, int(math.ceil(math.sqrt(cnt / budget))))
        tiled |= st > 1
        ii, jj = np.meshgrid(np.arange(i0, i1 + 1, st), np.arange(j0, j1 + 1, st))
        ii, jj = ii.ravel(), jj.ravel()
        ex = (np.minimum(ii + st - 1, i1) - ii) * a["ax"]
        ey = (np.minimum(jj + st - 1, j1) - jj) * a["by"]
        boxes.append(np.column_stack([a["b"][0] + ii * a["ax"], a["b"][1] + jj * a["by"],
                                      a["b"][2] + ii * a["ax"] + ex, a["b"][3] + jj * a["by"] + ey]))
        o = a["start"] + jj.astype(np.int64) * a["n1"] + ii
        order.append(o); dose.append(np.full(len(o), a["dose"])); defl.append(o)
    order, dose, defl, boxes = (np.concatenate(order), np.concatenate(dose),
                                np.concatenate(defl), np.vstack(boxes))
    srt = np.argsort(order, kind="stable")
    return dict(mode="box", total=total, tiled=bool(tiled), order=order[srt].tolist(),
                dose=np.round(dose[srt], 4).tolist(), defl=defl[srt].tolist(),
                box=np.round(boxes[srt], 4).ravel().tolist())


# ----------------------------------------------------------------- build ---
def build(q):
    t0 = time.time()
    src = q.get("source", "lattice")
    if src == "design":
        proj = q["design"]
        pat = D.to_pattern(proj, include_labels=q.get("labels", True), include_marks=q.get("marks", True))
        name = "".join(c if c.isalnum() or c in "_-" else "_" for c in str(proj.get("name") or "dessin"))
        fmt = "GDS"
    elif src == "gds":
        if not STATE["gds"]:
            raise ValueError("Déposez d'abord un fichier GDS.")
        doses = {(int(l["layer"]), int(l["datatype"])): float(l["dose"])
                 for l in q.get("layers", []) if l.get("use")}
        if not doses:
            raise ValueError("Aucune couche sélectionnée.")
        pat = G.Pattern()
        pat.add_gds(STATE["gds"], q.get("cell") or None, doses)
        name = os.path.splitext(os.path.basename(STATE["gds"]))[0]
        fmt = "GDS"
    else:
        pat = lattice_pattern(q["lattice"])
        name = q.get("name") or "reseau"
        fmt = "PYTHON"
    if not pat.shapes and not pat.arrays:
        raise ValueError("Le motif est vide.")
    n_in = pat.instances()
    if q.get("merge"):
        pat.merge_overlaps()
    s = G.Settings(bss_nm=float(q.get("bss", 10)), field_um=float(q.get("field", 520)),
                   subfield_um=float(q.get("subfield", 4.52)), voltage_kv=int(q.get("kv", 100)),
                   name=name, source_format=fmt,
                   array_mode="repeat" if q.get("repeat") else "subfield")
    pec = q.get("pec") or {}
    if pec.get("on"):
        s.array_mode = "explicit"
        if pat.arrays and pat.instances() > 400000:
            raise ValueError(
                "La correction de proximité donne une dose à chaque forme, ce que les grands "
                "réseaux ne portent pas encore : désactivez-la ou réduisez le réseau.")
        s.pec_beta_um = float(pec["beta"])
        s.pec_eta = float(pec["eta"])
        s.pec_alpha_nm = float(pec["alpha"])
        s.pec_dose_step = float(pec.get("step", 1)) / 100
        s.pec_ref_density = None if pec.get("ref") in (None, "", "min") else float(pec["ref"])
    path = os.path.join(TMP, name + ".gpf")
    rep = pat.write_gpf(path, s)
    # The viewer needs a compact description of large arrays: it reads a twin
    # file written with repeat vectors (same geometry, never downloaded).
    view_path = path
    if any("sites" not in a for a in pat.arrays) and s.array_mode == "subfield":
        import dataclasses
        try:
            twin = os.path.join(TMP, name + "_view.gpf")
            pat.write_gpf(twin, dataclasses.replace(s, array_mode="repeat"))
            view_path = twin
        except Exception:
            traceback.print_exc()
    view = load_view(view_path)
    with LOCK:
        STATE.update(gpf=path, name=name, view=view)
    meta = dict(view["meta"])
    meta["view_shapes"] = meta["shapes"]
    meta.update(shapes_in=n_in, after_merge=pat.instances(), origin_um=rep["origin_um"],
                unit_pieces=rep.get("unit_pieces_unique", 0),
                reused=rep.get("reused_from_cache", 0),
                pitch_um=rep["deflection_pitch_um"], file_size=rep["file_size"],
                deflections=rep["main_deflections"], shapes=max(meta["shapes"], rep["shapes_written"]),
                uncompressed_mb=rep["uncompressed_mb"], array_mode=s.array_mode,
                slivers_dropped=rep.get("slivers_dropped", 0),
                slivers_below_bss=rep.get("slivers_below_bss", 0),
                concave_split=rep.get("concave_split", 0),
                seconds=round(time.time() - t0, 2), generated=True,
                pec={k[4:]: v for k, v in rep.items() if k.startswith("pec_")} or None)
    return meta


# ---------------------------------------------------------------- server ---
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        """Errors raised by the HTTP layer itself are sent as JSON too, so the
        interface can show them instead of failing to parse an HTML page."""
        try:
            self._send(code, dict(error=f"Erreur du serveur gpfgen ({code}) : {message or ''}".strip()))
        except Exception:
            pass

    def _body(self):
        """Request body, or None (and an error already sent) if its size is missing or too large."""
        try:
            n = int(self.headers.get("Content-Length", 0))
        except ValueError:
            n = -1
        if n < 0:
            self._send(400, dict(error="Content-Length invalide"))
            return None
        if n > MAX_BODY:
            self._send(413, dict(error=f"Fichier trop gros ({n / 1024 ** 3:.1f} Go, au plus {MAX_BODY / 1024 ** 3:.0f} Go)"))
            self.close_connection = True
            return None
        return self.rfile.read(n)

    def _origins(self):
        port = self.server.server_address[1]
        return {f"127.0.0.1:{port}", f"localhost:{port}"}

    def _host_ok(self):
        """Refuse requests addressed to another host name (DNS rebinding)."""
        if self.headers.get("Host", "") in self._origins():
            return True
        self._send(403, dict(error="Hôte refusé"))
        return False

    def _post_ok(self, u):
        """A POST must come from the page served here: same origin and the right token."""
        origin = self.headers.get("Origin")
        if origin is not None and urlparse(origin).netloc not in self._origins():
            self._send(403, dict(error="Origine refusée"))
            return False
        tok = self.headers.get("X-MetaHAN-Token") or (parse_qs(u.query).get("t") or [""])[0]
        if not hmac.compare_digest(tok.encode(), TOKEN.encode()):
            self._send(403, dict(error="Jeton d'accès manquant ou faux : rechargez la page."))
            return False
        return True

    def _safe(self, fn):
        try:
            self._send(200, fn())
        except Exception as e:                     # shown in the interface
            traceback.print_exc()
            self._send(400, dict(error=str(e)))

    def do_GET(self):
        if not self._host_ok():
            return
        u = urlparse(self.path)
        if u.path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
        elif u.path == "/api/library":
            self._send(200, library_load())
        elif u.path == "/api/autosave":
            self._send(200, autosave_load())
        elif u.path == "/api/simruns":
            self._send(200, simruns_load())
        elif u.path == "/api/settings":
            self._safe(lambda: dict(settings(), devices=devices(), gpupack=gpupack.status(),
                                    frozen=bool(getattr(sys, "frozen", False))))
        elif u.path == "/api/gpu":
            self._safe(lambda: gpupack.status(card=False))
        elif u.path == "/api/materials":
            self._safe(materials_load)
        elif u.path == "/api/sim/status":
            import simulate
            self._safe(lambda: simulate.status(parse_qs(u.query)["id"][0]))
        elif u.path == "/api/about":
            self._safe(about)
        elif u.path == "/licenses":
            with open(os.path.join(HERE, "THIRD_PARTY_LICENSES.txt"), "rb") as fh:
                self._send(200, fh.read(), "text/plain; charset=utf-8")
        elif u.path == "/api/ping":
            self._send(200, dict(app="gpfgen", version=G.__version__))
        elif u.path == "/":
            with open(os.path.join(HERE, "gpfgen_ui.html"), "rb") as fh:
                page = fh.read().replace(b'<html lang="fr">', f'<html lang="{language()}">'.encode(), 1)
                page = page.replace(b"__METAHAN_TOKEN__", TOKEN.encode(), 1)
            self._send(200, page, "text/html; charset=utf-8")
        elif u.path == "/api/shapes":
            q = parse_qs(u.query)
            v = STATE["view"]
            if not v:
                return self._send(200, dict(mode="poly", total=0, order=[], dose=[], defl=[], pts=[]))
            self._safe(lambda: shapes_in(v, *(float(q[k][0]) for k in ("x0", "y0", "x1", "y1"))))
        elif u.path == "/api/download" and STATE["gpf"]:
            with open(STATE["gpf"], "rb") as fh:
                self._send(200, fh.read(), "application/octet-stream",
                           {"Content-Disposition": f'attachment; filename="{STATE["name"]}.gpf"'})
        else:
            self._send(404, dict(error="introuvable"))

    def do_POST(self):
        u = urlparse(self.path)
        if not (self._host_ok() and self._post_ok(u)):
            self.close_connection = True
            return
        raw = self._body()
        if raw is None:
            return
        fname = os.path.basename(unquote(self.headers.get("X-Name", "upload"))) or "upload"
        if u.path == "/api/gds":
            def f():
                path = os.path.join(TMP, fname)
                open(path, "wb").write(raw)
                STATE["gds"] = path
                return gds_summary(path)
            self._safe(f)
        elif u.path == "/api/gpf":
            def f():
                path = os.path.join(TMP, "inspect_" + fname)
                open(path, "wb").write(raw)
                view = load_view(path)
                with LOCK:
                    STATE.update(gpf=path, name=os.path.splitext(fname)[0], view=view)
                return dict(view["meta"], generated=False, view_shapes=view["meta"]["shapes"])
            self._safe(f)
        elif u.path == "/api/build":
            self._safe(lambda: build(json.loads(raw or b"{}")))
        elif u.path == "/api/design/check":
            self._safe(lambda: dict(results=D.check(json.loads(raw))))
        elif u.path == "/api/design/view":
            def f():
                q = json.loads(raw)
                return D.view(q["ms"], q["box"], int(q.get("px", 0)))
            self._safe(f)
        elif u.path == "/api/settings":
            self._safe(lambda: set_settings(json.loads(raw)))
        elif u.path == "/api/materials":
            self._safe(lambda: materials_save(json.loads(raw)))
        elif u.path == "/api/gpu/install":
            self._safe(lambda: gpupack.start(gpu_done))
        elif u.path == "/api/gpu/cancel":
            self._safe(gpupack.cancel)
        elif u.path == "/api/gpu/remove":
            def f():
                r = gpupack.remove()
                if settings().get("device") in ("gpu", "auto"):
                    set_settings(dict(device="cpu"))
                return r
            self._safe(f)
        elif u.path == "/api/sim/start":
            import simulate
            self._safe(lambda: simulate.start(json.loads(raw), sim_backend))
        elif u.path == "/api/sim/cancel":
            import simulate
            self._safe(lambda: simulate.cancel(json.loads(raw)["id"]))
        elif u.path == "/api/autosave":
            self._safe(lambda: autosave(json.loads(raw)))
        elif u.path == "/api/simruns":
            self._safe(lambda: simruns_save(json.loads(raw)))
        elif u.path == "/api/design/gap":
            def f():
                q = json.loads(raw)
                x, y = D.set_atom_gap(q["ms"], int(q["i"]), int(q["j"]), float(q["gap"]), q.get("direction", "line"))
                return dict(x=x, y=y)
            self._safe(f)
        elif u.path == "/api/design/gds":
            try:
                q = json.loads(raw)
                proj = q["project"]
                path = os.path.join(TMP, "export.gds")
                D.to_gds(proj, path, only=q.get("only"), substrate_outline=q.get("outline", False))
                name = "".join(c if c.isalnum() or c in "_-" else "_" for c in str(q.get("name") or proj.get("name") or "dessin"))
                with open(path, "rb") as fh:
                    self._send(200, fh.read(), "application/octet-stream",
                               {"Content-Disposition": f'attachment; filename="{name}.gds"'})
            except Exception as e:
                traceback.print_exc()
                self._send(400, dict(error=str(e)))
        elif u.path == "/api/library":
            self._safe(lambda: library_save(json.loads(raw)))
        else:
            self._send(404, dict(error="introuvable"))


def main():
    port = next((int(a) for a in sys.argv[1:] if a.isdigit()), 8765)
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}"
    print(f"MetaHAN : interface sur {url}   (Ctrl+C pour arrêter)")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
