# PyInstaller recipe for the Windows installer.  Build MetaHAN.exe first, then:
#     pyinstaller metahan.spec  &&  pyinstaller metahan_setup.spec      ->  dist/MetaHAN_Setup.exe
block_cipher = None
a = Analysis(["metahan_setup.py"], pathex=["."],
             datas=[("dist/MetaHAN.exe", "payload"), ("THIRD_PARTY_LICENSES.txt", "payload"), ("setup_ui.html", "."), ("gpupack.json", "."),
                    ("assets/metahan.ico", "assets")],
             hiddenimports=["gpupack", "winstall"],
             excludes=["matplotlib", "tkinter", "PyQt5", "PyQt6", "PySide2", "PySide6", "IPython", "pandas", "scipy",
                       "numpy", "shapely", "gdstk", "torch"],
             noarchive=False)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="MetaHAN_Setup", console=False,
          icon="assets/metahan.ico", upx=False, runtime_tmpdir=None)
