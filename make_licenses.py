"""
make_licenses : writes THIRD_PARTY_LICENSES.txt and third_party.json, the notices of the
software that MetaHAN.exe carries, from the build environment (.venv). Run it before
PyInstaller (build_windows.bat does), so that versions and texts follow the libraries.

    python make_licenses.py [site-packages folder]
"""
from __future__ import annotations

import glob
import json
import os
import re
import sys
import sysconfig

HERE = os.path.dirname(os.path.abspath(__file__))
SITE = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, ".venv", "Lib", "site-packages")
if not os.path.isdir(SITE):
    SITE = sysconfig.get_paths()["purelib"]

# (pip name, shown name, what it does in Meta HAN, licence, extra licence files under dist-info)
PACKAGES = [
    ("numpy", "NumPy", "calcul numérique ; inclut OpenBLAS, LAPACK et le runtime GCC", "BSD-3-Clause (et licences incluses)"),
    ("shapely", "Shapely", "géométrie des polygones ; inclut GEOS (LGPL 2.1)", "BSD-3-Clause ; GEOS : LGPL-2.1"),
    ("gdstk", "gdstk", "lecture et écriture des fichiers GDSII", "BSL-1.0"),
    ("pywebview", "pywebview", "fenêtre de l'application", "BSD-3-Clause"),
    ("bottle", "Bottle", "utilisé par pywebview", "MIT"),
    ("proxy_tools", "proxy_tools", "utilisé par pywebview", "MIT"),
    ("pythonnet", "Python.NET", "utilisé par pywebview sous Windows", "MIT"),
    ("clr_loader", "clr-loader", "utilisé par Python.NET", "MIT"),
    ("cffi", "cffi", "utilisé par clr-loader", "MIT-0"),
    ("pycparser", "pycparser", "utilisé par cffi", "BSD-3-Clause"),
    ("typing_extensions", "typing_extensions", "utilisé par pywebview", "PSF-2.0"),
    ("packaging", "packaging", "utilisé par pywebview", "Apache-2.0 ou BSD-2-Clause"),
    ("setuptools", "setuptools", "utilisé par pywebview", "MIT"),
    ("pyinstaller", "PyInstaller (programme de démarrage)", "assemble MetaHAN.exe",
     "GPL-2.0-or-later avec exception pour les programmes distribués, y compris commerciaux"),
]

# proxy_tools ships no licence file: its metadata says MIT, author Jonathan Tushman
MIT = """Permission is hereby granted, free of charge, to any person obtaining a copy of this software
and associated documentation files (the "Software"), to deal in the Software without restriction,
including without limitation the rights to use, copy, modify, merge, publish, distribute,
sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or
substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT
NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT
OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE."""


def dist_info(name):
    hits = glob.glob(os.path.join(SITE, f"{name}-*.dist-info"))
    if not hits:
        sys.exit(f"{name} introuvable dans {SITE}")
    d = hits[0]
    version = re.match(rf"{re.escape(name)}-(.+)\.dist-info$", os.path.basename(d)).group(1)
    meta = open(os.path.join(d, "METADATA"), encoding="utf-8", errors="replace").read()
    url = (re.search(r"^Home-page: (.+)$", meta, re.M) or re.search(r"^Project-URL: [^,]*(?:[Ss]ource|[Hh]ome|[Rr]epository)[^,]*, (.+)$", meta, re.M)
           or re.search(r"^Project-URL: [^,]+, (.+)$", meta, re.M))
    files = sorted(glob.glob(os.path.join(d, "licenses", "**", "*"), recursive=True))
    files = [f for f in files if os.path.isfile(f)] or sorted(
        f for f in glob.glob(os.path.join(d, "*")) if re.search(r"LICEN[CS]E|COPYING|NOTICE", os.path.basename(f), re.I))
    return version, (url.group(1).strip() if url else ""), files, d


def read(p):
    return open(p, encoding="utf-8", errors="replace").read().strip("\n")


def main():
    pyver = "{}.{}.{}".format(*sys.version_info[:3])
    pylic = os.path.join(sys.base_prefix, "LICENSE.txt")
    if not os.path.exists(pylic):
        pylic = os.path.join(sys.base_prefix, "LICENSE")
    wv = os.path.join(HERE, "licenses")

    comps = [dict(name="Python", version=pyver, role="interpréteur et bibliothèque standard ; inclut OpenSSL, libffi, SQLite, bzip2, xz, zlib",
                  license="PSF-2.0 (et licences incluses)", url="https://www.python.org", texts=[pylic])]
    for pip, shown, role, lic in PACKAGES:
        v, url, files, _ = dist_info(pip)
        c = dict(name=shown, version=v, role=role, license=lic, url=url, texts=files)
        if pip == "proxy_tools" and not files:
            c["inline"] = "Copyright (c) Jonathan Tushman\n\n" + MIT
        comps.append(c)
    comps.append(dict(name="Microsoft WebView2 SDK", version="1.0.3856.49", role="affichage de l'interface (fournis avec pywebview)",
                      license="BSD (Microsoft) ; avis de tiers inclus",
                      url="https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.3856.49",
                      texts=[os.path.join(wv, "WebView2_LICENSE.txt"), os.path.join(wv, "WebView2_NOTICE.txt")]))
    comps.append(dict(name="Microsoft Visual C++ Runtime", version="14", role="bibliothèques système de Windows",
                      license="Microsoft Distributable Code (redistribution autorisée)",
                      url="https://learn.microsoft.com/cpp/windows/redistributing-visual-cpp-files", texts=[],
                      inline="These files are Microsoft Distributable Code, redistributed under the terms of the "
                             "Microsoft Visual Studio license. Copyright (c) Microsoft Corporation. All rights reserved."))

    # downloaded on the user's request, never shipped inside MetaHAN.exe
    gpu = [dict(name="PyTorch", role="calcul sur carte graphique, téléchargé depuis pytorch.org si vous le choisissez",
                license="BSD-3-Clause", url="https://github.com/pytorch/pytorch/blob/main/LICENSE"),
           dict(name="NVIDIA CUDA (bibliothèques)", role="téléchargées avec PyTorch",
                license="NVIDIA Software License Agreement", url="https://docs.nvidia.com/cuda/eula/")]

    out = ["Meta HAN — THIRD-PARTY SOFTWARE NOTICES / AVIS DE LOGICIELS TIERS", "=" * 72, "",
           "Meta HAN (c) 2026 Mustafa Yücel. The notices below concern only the third-party components.", "",
           "Meta HAN includes the open-source software listed below. Each component remains under its own",
           "licence, reproduced in full in this file.",
           "Meta HAN contient les logiciels libres ci-dessous ; chacun reste sous sa propre licence,",
           "reproduite en entier dans ce fichier.", "",
           "GEOS (in Shapely) is licensed under the GNU LGPL 2.1. It is used unmodified; its source code is",
           "available at https://libgeos.org. Under the LGPL you may replace it with a modified version.", "",
           "Downloaded only if you choose the graphics card (not included in MetaHAN.exe):"]
    out += [f"  - {g['name']}: {g['license']}  {g['url']}" for g in gpu]
    out += ["", "SUMMARY", "-" * 72]
    out += [f"  {c['name']} {c['version']}  —  {c['license']}" for c in comps]
    for c in comps:
        out += ["", "", "=" * 72, f"{c['name']} {c['version']}", c["url"], "=" * 72]
        if c.get("inline"):
            out += ["", c["inline"]]
        for f in c["texts"]:
            if not os.path.exists(f):
                sys.exit(f"texte de licence manquant : {f}")
            if len(c["texts"]) > 1:
                out += ["", f"--- {os.path.basename(f)} ---"]
            out += ["", read(f)]
    text = "\n".join(out) + "\n"
    open(os.path.join(HERE, "THIRD_PARTY_LICENSES.txt"), "w", encoding="utf-8", newline="\n").write(text)
    summary = dict(components=[{k: c[k] for k in ("name", "version", "role", "license", "url")} for c in comps], gpu=gpu)
    json.dump(summary, open(os.path.join(HERE, "third_party.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"THIRD_PARTY_LICENSES.txt : {len(comps)} composants, {len(text) // 1024} Ko")


if __name__ == "__main__":
    main()
