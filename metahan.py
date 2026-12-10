"""MetaHAN desktop launcher.

Starts the local MetaHAN server on a free port and shows the interface in its
own window (pywebview). Without pywebview, or with --browser, the interface
opens in the default web browser instead.

    python metahan.py            # own window
    python metahan.py --browser  # in the web browser
"""
from __future__ import annotations

import base64
import os
import shutil
import sys
import threading
import time
import webbrowser

# The simulations solve many small matrices on several threads: one BLAS thread each is
# 2 to 30 times faster than letting BLAS spread every small product over all the cores.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")

from http.server import ThreadingHTTPServer

HERE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import gpfgen_app as A  # noqa: E402

TITLE = "Meta HAN"


def start_server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), A.Handler)       # port 0: any free port
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


class Api:
    """Functions the page can call as window.pywebview.api.<name>()."""

    def __init__(self):
        self._window = None

    def _ask(self, name):
        import webview
        kind = getattr(getattr(webview, "FileDialog", None), "SAVE", None) or webview.SAVE_DIALOG
        ext = os.path.splitext(name)[1].lstrip(".")
        one, every = ("Fichier {}", "Tous les fichiers") if A.language() == "fr" else ("{} file", "All files")
        types = (f"{one.format(ext.upper())} (*.{ext})", f"{every} (*.*)") if ext else ()
        r = self._window.create_file_dialog(kind, save_filename=name, file_types=types)
        if not r:
            return None
        path = r if isinstance(r, str) else r[0]
        if ext and not path.lower().endswith("." + ext.lower()):
            path += "." + ext
        return path

    def save_bytes(self, name, b64):
        path = self._ask(name)
        if path:
            with open(path, "wb") as fh:
                fh.write(base64.b64decode(b64))
        return path

    def save_gpf(self):
        src = A.STATE.get("gpf")
        if not src or not os.path.exists(src):
            return None
        path = self._ask(f"{A.STATE.get('name') or 'motif'}.gpf")
        if path:
            shutil.copyfile(src, path)
        return path


def gpu_check(path):
    """MetaHAN.exe --gpu-check out.json: does the GPU module load and compute here? (run by the installer)"""
    import json
    out = {}
    try:
        import rcwa
        out = rcwa.devices()
        if out.get("gpu"):
            import numpy as np
            be = rcwa.backend("gpu", True)
            a = be.arr(np.eye(4) * 2)
            out["solve_ok"] = bool(abs(be.out(be.solve(a, a))[0, 0] - 1) < 1e-5)
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(out, fh)


def main():
    if "--uninstall" in sys.argv:
        import winstall
        winstall.uninstall(A.language(), quiet="--quiet" in sys.argv)
        return
    if "--gpu-check" in sys.argv:
        gpu_check(sys.argv[sys.argv.index("--gpu-check") + 1])
        return
    srv, url = start_server()
    print(f"{TITLE} : {url}", flush=True)
    use_browser = "--browser" in sys.argv
    if not use_browser:
        try:
            import webview
        except Exception:
            use_browser = True
    if use_browser:
        webbrowser.open(url)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
        srv.shutdown()
        return
    api = Api()
    webview.settings["ALLOW_DOWNLOADS"] = True
    win = webview.create_window(TITLE, url, js_api=api, width=1500, height=950, min_size=(1000, 650),
                                background_color="#0B1526", text_select=True)
    api._window = win
    icon = os.path.join(HERE, "assets", "metahan.ico" if sys.platform == "win32" else "metahan.png")
    try:
        webview.start(icon=icon if os.path.exists(icon) else None)
    finally:
        srv.shutdown()


if __name__ == "__main__":
    main()
