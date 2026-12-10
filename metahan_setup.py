"""Meta HAN installer (Windows): MetaHAN_Setup.exe.

Asks where to install and whether the simulations should use an NVIDIA graphics card. With
the GPU, it downloads the GPU module (PyTorch CUDA, see gpupack.py) once, checks that the
installed program sees the card, and sets Meta HAN to compute on it. For the current user
only: no administrator rights. Uninstall from Settings > Apps, or MetaHAN.exe --uninstall.

    python metahan_setup.py        (needs dist/MetaHAN.exe; built into MetaHAN_Setup.exe by metahan_setup.spec)
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

HERE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import gpupack  # noqa: E402
import winstall as W  # noqa: E402

VERSION = "0.6.0"
SET_PATH = os.path.join(os.path.expanduser("~"), ".gpfgen", "settings.json")


def payload():
    for p in (os.path.join(HERE, "payload", W.EXE), os.path.join(HERE, "dist", W.EXE)):
        if os.path.exists(p):
            return p
    raise FileNotFoundError("MetaHAN.exe introuvable : construisez-le d'abord (pyinstaller metahan.spec)")


def system_lang():
    try:
        with open(SET_PATH, encoding="utf-8") as fh:
            lang = json.load(fh).get("lang")
            if lang in ("fr", "en"):
                return lang
    except Exception:
        pass
    try:
        import ctypes
        return "fr" if ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF == 0x0C else "en"
    except Exception:
        return "en"


def save_settings(**kw):
    cur = {}
    try:
        with open(SET_PATH, encoding="utf-8") as fh:
            cur = json.load(fh)
    except Exception:
        pass
    cur.update(kw)
    os.makedirs(os.path.dirname(SET_PATH), exist_ok=True)
    with open(SET_PATH, "w", encoding="utf-8") as fh:
        json.dump(cur, fh, indent=1)


class Api:
    def __init__(self):
        self._window = None
        self._state = dict(step="", steps={}, error="", gpu=None)
        self._folder = None

    # ---- page 1
    def info(self):
        st = gpupack.status()
        folder = W.registered() or W.default_folder()
        try:
            free = shutil.disk_usage(os.path.expanduser("~")).free
        except Exception:
            free = 0
        return dict(lang=system_lang(), folder=folder, update=bool(W.registered()), version=VERSION,
                    app_mb=round(os.path.getsize(payload()) / 1e6), free_gb=round(free / 1e9, 1), gpu=st)

    def browse(self, current):
        import webview
        kind = getattr(getattr(webview, "FileDialog", None), "FOLDER", None) or webview.FOLDER_DIALOG
        r = self._window.create_file_dialog(kind, directory=os.path.dirname(current) if current else "")
        if not r:
            return None
        path = r if isinstance(r, str) else r[0]
        return path if os.path.basename(path.rstrip("\\/")).lower() == W.NAME.lower() else os.path.join(path, W.NAME)

    def set_lang(self, lang):
        save_settings(lang="fr" if lang == "fr" else "en")

    # ---- page 2
    def install(self, opts):
        self._state = dict(step="copy", steps={}, error="", gpu=None, job={})
        threading.Thread(target=self._run, args=(opts,), daemon=True).start()
        return True

    def progress(self):
        s = dict(self._state)
        if s.get("step") == "gpu":
            s["job"] = dict(gpupack.JOB)
        return s

    def skip_gpu(self):
        gpupack.cancel()
        return True

    def _mark(self, step, value):
        self._state["steps"][step] = value

    def _run(self, opts):
        try:
            folder = os.path.abspath(opts["folder"])
            self._folder = folder
            exe = os.path.join(folder, W.EXE)
            # 1. the program
            os.makedirs(folder, exist_ok=True)
            tmp = exe + ".new"
            shutil.copyfile(payload(), tmp)
            for attempt in range(10):
                try:
                    os.replace(tmp, exe)
                    break
                except PermissionError:
                    if attempt == 9:
                        os.remove(tmp)
                        raise RuntimeError("busy")
                    time.sleep(0.5)
            lic = os.path.join(os.path.dirname(payload()), "THIRD_PARTY_LICENSES.txt")
            if os.path.exists(lic):                                   # notices of the bundled libraries
                shutil.copyfile(lic, os.path.join(folder, "THIRD_PARTY_LICENSES.txt"))
            self._mark("copy", "ok")
            # 2. shortcuts, uninstall entry, preferences
            self._state["step"] = "links"
            start_menu, desktop = W.shortcut_paths()
            W.make_shortcut(start_menu, exe)
            if opts.get("desktop"):
                W.make_shortcut(desktop, exe)
            elif os.path.exists(desktop):
                os.remove(desktop)
            W.register(folder, VERSION, os.path.getsize(exe))
            save_settings(lang=opts.get("lang", "en"), device="cpu")
            self._mark("links", "ok")
            # 3. the GPU module
            if opts.get("gpu"):
                self._state["step"] = "gpu"
                if not gpupack.status(card=False)["up_to_date"]:
                    gpupack.STOP.clear()
                    gpupack.JOB.clear()
                    gpupack.JOB.update(state="download", done=0, total=0, start=0, t0=time.time())
                    try:
                        gpupack.install()
                        gpupack.JOB["state"] = "done"
                    except gpupack.Cancelled:
                        gpupack.JOB["state"] = "cancelled"
                        self._mark("gpu", "skipped")
                    except Exception as e:
                        gpupack.JOB.update(state="error", error=str(e))
                        self._mark("gpu", "error:" + str(e))
                if "gpu" not in self._state["steps"]:
                    self._mark("gpu", "ok")
                    # 4. does the installed program see the card?
                    self._state["step"] = "check"
                    out = os.path.join(tempfile.gettempdir(), "metahan_gpu_check.json")
                    if os.path.exists(out):
                        os.remove(out)
                    subprocess.run([exe, "--gpu-check", out], timeout=300, creationflags=W.NOWIN)
                    with open(out, encoding="utf-8") as fh:
                        r = json.load(fh)
                    os.remove(out)
                    self._state["gpu"] = r
                    if r.get("gpu") and r.get("solve_ok"):
                        save_settings(device="gpu", gpu_single=True)
                        self._mark("check", "ok")
                    else:
                        self._mark("check", "error:" + (r.get("error") or r.get("torch_error") or "no-gpu"))
                    W.register(folder, VERSION, os.path.getsize(exe) + 4.2e9)
            self._state["step"] = "done"
        except Exception as e:
            self._state.update(step="failed", error=str(e) or type(e).__name__)

    # ---- page 3
    def launch(self):
        exe = os.path.join(self._folder or W.registered() or W.default_folder(), W.EXE)
        subprocess.Popen([exe], cwd=os.path.dirname(exe), close_fds=True)
        self.close()

    def close(self):
        threading.Timer(0.1, self._window.destroy).start()


def main():
    import webview
    if os.environ.get("METAHAN_DEBUG_PORT"):                    # automated tests drive the page through it
        webview.settings["REMOTE_DEBUGGING_PORT"] = int(os.environ["METAHAN_DEBUG_PORT"])
    api = Api()
    with open(os.path.join(HERE, "setup_ui.html"), encoding="utf-8") as fh:
        html = fh.read()
    win = webview.create_window("Meta HAN : installation", html=html, js_api=api, width=760, height=640,
                                resizable=False, background_color="#13264F")
    api._window = win
    icon = os.path.join(HERE, "assets", "metahan.ico")
    webview.start(icon=icon if os.path.exists(icon) else None)


if __name__ == "__main__":
    main()
