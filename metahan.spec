# PyInstaller recipe for MetaHAN.  Build with:  pyinstaller metahan.spec
# Windows -> dist/MetaHAN.exe (one file)   macOS -> dist/MetaHAN.app   Linux -> dist/MetaHAN
import os
import sys
from PyInstaller.utils.hooks import collect_submodules

block_cipher = None
datas = [("gpfgen_ui.html", "."), ("gpupack.json", "."), ("assets/metahan.png", "assets"),
         ("THIRD_PARTY_LICENSES.txt", "."), ("third_party.json", ".")]          # from make_licenses.py

# The GPU module (PyTorch CUDA, several GB) is not inside the program: it is downloaded on demand
# into ~/.gpfgen/gpu by the installer or from Settings (gpupack.py) and imported from there. So the
# program carries the whole Python standard library, which PyTorch imports from.
SKIP = {"tkinter", "turtle", "turtledemo", "idlelib", "test", "lib2to3", "ensurepip", "venv", "pydoc_data",
        "distutils", "msilib", "curses", "readline", "this", "antigravity", "__phello__", "_tkinter", "xxlimited"}
stdlib = []
for name in sorted(sys.stdlib_module_names):
    if name in SKIP or name.startswith("_test") or name.startswith("_xx"):
        continue
    try:
        stdlib += collect_submodules(name, filter=lambda n: ".test" not in n and "idle_test" not in n)
    except Exception:
        stdlib.append(name)

if sys.platform == "win32":
    # Visual C++ runtime for PyTorch on computers without the redistributable (Microsoft permits shipping these)
    sysdir = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
    for dll in ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll",
                "concrt140.dll", "vcomp140.dll"):
        if os.path.exists(os.path.join(sysdir, dll)):
            datas.append((os.path.join(sysdir, dll), "vcrt"))

a = Analysis(["metahan.py"], pathex=["."], datas=datas,
             hiddenimports=["gpfgen", "gdsdesign", "phasefunc", "gpfgen_app", "rcwa", "materials", "simulate",
                            "gpupack", "winstall", "shapely", "gdstk"] + stdlib,
             excludes=["matplotlib", "tkinter", "PyQt5", "PyQt6", "PySide2", "PySide6", "IPython", "pandas", "scipy", "torch"],
             noarchive=False)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)
icon = "assets/metahan.icns" if sys.platform == "darwin" else "assets/metahan.ico"
if sys.platform == "darwin":
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="MetaHAN", console=False, icon=icon)
    coll = COLLECT(exe, a.binaries, a.datas, name="MetaHAN")
    app = BUNDLE(coll, name="MetaHAN.app", icon=icon, bundle_identifier="app.metahan.desktop",
                 info_plist={"CFBundleShortVersionString": "1.0.0", "NSHighResolutionCapable": True})
else:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="MetaHAN", console=False, icon=icon,
              upx=False, runtime_tmpdir=None)
