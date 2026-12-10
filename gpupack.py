"""
gpupack : the optional GPU module of Meta HAN (PyTorch with CUDA), installed on demand.

Like the GPU option of a 3D renderer, the user only picks "GPU": this module downloads the
pinned PyTorch CUDA wheels listed in gpupack.json from download.pytorch.org / pypi.org,
checks each one against its SHA-256, unpacks them into ~/.gpfgen/gpu/site-packages and puts
that folder on sys.path at startup. Nothing else on the computer is touched: no Python, no
CUDA toolkit; the NVIDIA driver is the only requirement (the CUDA libraries are in the wheel).

    status()            what is installed, the card, the driver, the running job
    start()             download + install in a background thread (progress in status()["job"])
    cancel()            stop the running job (the downloaded part is kept for a resume)
    activate()          put the installed module on sys.path (call before importing torch)
    remove()            delete the module (at the next start if it is in use)
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import threading
import time
import urllib.request
import zipfile

HERE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.join(os.path.expanduser("~"), ".gpfgen", "gpu")
SITE = os.path.join(ROOT, "site-packages")
MARK = os.path.join(ROOT, "installed.json")
DROP = os.path.join(ROOT, "remove-me")
DL = os.path.join(ROOT, "download")

JOB = {"state": "idle"}          # idle | download | unpack | check | done | error | cancelled
LOCK = threading.Lock()
STOP = threading.Event()


def manifest():
    with open(os.path.join(HERE, "gpupack.json"), encoding="utf-8") as fh:
        return json.load(fh)


def compatible(m=None):
    """The pinned wheels are for one platform and one Python version (gpupack.json)."""
    import platform
    m = m or manifest()
    return (sys.platform == "win32" and platform.machine().lower() in ("amd64", "x86_64")
            and f"{sys.version_info[0]}.{sys.version_info[1]}" == m["python"])


def installed():
    """The manifest of the installed module, or None."""
    try:
        with open(MARK, encoding="utf-8") as fh:
            m = json.load(fh)
        return m if os.path.isdir(SITE) and not os.path.exists(DROP) else None
    except Exception:
        return None


def nvidia():
    """The NVIDIA card and driver as the driver reports them (None without NVIDIA driver)."""
    import subprocess
    exe = shutil.which("nvidia-smi") or os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvidia-smi.exe")
    if not os.path.exists(exe):
        return None
    try:
        r = subprocess.run([exe, "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=6,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        name, mem, drv = [s.strip() for s in r.stdout.strip().splitlines()[0].rsplit(",", 2)]
        return dict(name=name, memory_gb=round(float(mem) / 1024, 1), driver=drv)
    except Exception:
        return None


def _version(s):
    try:
        return tuple(int(p) for p in str(s).split("."))
    except Exception:
        return ()


def status(card=True):
    m = manifest()
    inst = installed()
    out = dict(installed=bool(inst), compatible=compatible(m), id=(inst or {}).get("id"), up_to_date=bool(inst) and inst.get("id") == m["id"],
               download_gb=round(sum(f["size"] for f in m["files"]) / 1e9, 1),
               disk_gb=round(m.get("unpacked", 0) / 1e9, 1), min_driver=m["min_driver"], torch=m["torch"],
               cuda=m["cuda"], folder=ROOT, job=dict(JOB))
    if card:
        nv = nvidia()
        out["nvidia"] = nv
        out["driver_ok"] = bool(nv) and _version(nv["driver"]) >= _version(m["min_driver"])
    return out


def activate():
    """Put the installed module on sys.path, and finish a removal asked during the last run."""
    if os.path.exists(DROP):
        shutil.rmtree(ROOT, ignore_errors=True)
        return False
    if not installed() or not compatible():
        return False
    if SITE not in sys.path:
        sys.path.insert(0, SITE)
    _vc_runtime()
    lib = os.path.join(SITE, "torch", "lib")
    if os.name == "nt" and os.path.isdir(lib):
        try:
            os.add_dll_directory(lib)
        except Exception:
            pass
    return True


VCRT = ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll",
        "concrt140.dll", "vcomp140.dll")


def _vc_runtime():
    """PyTorch needs the Microsoft Visual C++ runtime. When Windows does not have it, load the copy
    shipped with Meta HAN (folder vcrt, redistributable files): once loaded, PyTorch finds it by name."""
    if os.name != "nt":
        return
    import ctypes
    for name in VCRT:
        try:
            ctypes.WinDLL(name)
        except OSError:
            path = os.path.join(HERE, "vcrt", name)
            if os.path.exists(path):
                try:
                    ctypes.WinDLL(path)
                except OSError:
                    pass


def remove():
    """Delete the module; if this process has loaded it, the files are locked: delete them at the next start."""
    cancel()
    if "torch" in sys.modules or not _rmtree(ROOT):
        os.makedirs(ROOT, exist_ok=True)
        open(DROP, "w").close()
        return dict(removed=False, at_next_start=True)
    return dict(removed=True, at_next_start=False)


def _rmtree(path):
    shutil.rmtree(path, ignore_errors=True)
    return not os.path.exists(path)


def cancel():
    STOP.set()
    return dict(JOB)


def start(on_done=None):
    """Download and install in a background thread; the progress is in JOB."""
    with LOCK:
        if JOB.get("state") in ("download", "unpack", "check"):
            return dict(JOB)
        STOP.clear()
        JOB.clear()
        JOB.update(state="download", done=0, total=0, file="", error="", t0=time.time())
    threading.Thread(target=_run, args=(on_done,), daemon=True).start()
    return dict(JOB)


def _set(**kw):
    with LOCK:
        JOB.update(kw)


class Cancelled(Exception):
    pass


def _run(on_done):
    try:
        install()
        _set(state="check")
        if on_done:                     # e.g. load the module and look for the card
            on_done()
        _set(state="done")
    except Cancelled:
        _set(state="cancelled")
    except Exception as e:
        _set(state="error", error=str(e) or type(e).__name__)


def install():
    m = manifest()
    if not compatible(m):
        raise RuntimeError(f"module GPU prévu pour Windows 64 bits et Python {m['python']} seulement")
    files = m["files"]
    total = sum(f["size"] for f in files)
    os.makedirs(DL, exist_ok=True)
    if os.path.exists(DROP):
        os.remove(DROP)
    have = sum(min(_size(_part(f)), f["size"]) for f in files)
    need = (total - have) + m.get("unpacked", 3 * total) + 0.5e9
    free = shutil.disk_usage(os.path.dirname(ROOT) if os.path.exists(os.path.dirname(ROOT)) else os.path.expanduser("~")).free
    if free < need:
        raise RuntimeError(f"espace disque insuffisant : {need / 1e9:.1f} Go nécessaires, {free / 1e9:.1f} Go libres")
    _set(total=total, done=have, start=have, t0=time.time())     # start, t0: for the time left

    base = 0
    for f in files:
        _set(file=f["name"])
        _download(f, base)
        base += f["size"]
        _set(done=base)

    _set(state="unpack", done=0, total=len(files))
    tmp = SITE + ".new"
    shutil.rmtree(tmp, ignore_errors=True)
    for i, f in enumerate(files):
        if STOP.is_set():
            raise Cancelled()
        _set(file=f["name"], done=i)
        with zipfile.ZipFile(_part(f)) as z:
            for info in z.infolist():
                if STOP.is_set():
                    raise Cancelled()
                name = info.filename
                if name.startswith("/") or ".." in name.split("/"):
                    raise RuntimeError(f"archive invalide : {f['name']}")
                z.extract(info, tmp)
    if os.path.exists(SITE) and not _rmtree(SITE):
        raise RuntimeError("l'ancien module GPU est en cours d'utilisation : fermez Meta HAN et recommencez")
    os.replace(tmp, SITE)
    with open(MARK, "w", encoding="utf-8") as fh:
        json.dump(dict(id=m["id"], torch=m["torch"], cuda=m["cuda"], date=time.strftime("%Y-%m-%d")), fh)
    shutil.rmtree(DL, ignore_errors=True)
    _set(state="check", done=len(files))


def _part(f):
    return os.path.join(DL, f["url"].rsplit("/", 1)[-1].replace("%2B", "+"))


def _size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _download(f, base):
    """One file, resumed where a previous try stopped, checked against its SHA-256."""
    path = _part(f)
    for attempt in range(4):
        have = _size(path)
        if have > f["size"]:
            os.remove(path)
            have = 0
        h = hashlib.sha256()
        if have:
            with open(path, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 22), b""):
                    h.update(chunk)
        try:
            if have < f["size"]:
                req = urllib.request.Request(f["url"], headers={"User-Agent": "MetaHAN-gpupack",
                                                                **({"Range": f"bytes={have}-"} if have else {})})
                with urllib.request.urlopen(req, timeout=60) as r:
                    if have and r.status != 206:                    # no resume: start again
                        have, h = 0, hashlib.sha256()
                        open(path, "wb").close()
                    with open(path, "ab") as out:
                        while True:
                            if STOP.is_set():
                                raise Cancelled()
                            chunk = r.read(1 << 20)
                            if not chunk:
                                break
                            out.write(chunk)
                            h.update(chunk)
                            have += len(chunk)
                            _set(done=base + have)
        except (Cancelled, KeyboardInterrupt):
            raise
        except Exception as e:
            if attempt == 3:
                raise RuntimeError(f"téléchargement impossible ({f['name']}) : {e}")
            time.sleep(2 + 3 * attempt)
            continue
        if have == f["size"] and h.hexdigest() == f["sha256"]:
            return
        os.remove(path)                                             # corrupted: from scratch
        if attempt == 3:
            raise RuntimeError(f"fichier corrompu ({f['name']}) : empreinte SHA-256 différente")
    raise RuntimeError(f"téléchargement impossible ({f['name']})")
