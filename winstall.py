"""
winstall : install and uninstall Meta HAN on Windows, for the current user only (no administrator).

    folder      %LOCALAPPDATA%\\Programs\\Meta HAN\\MetaHAN.exe
    shortcuts   Start menu (always), desktop (optional)
    entry       Settings > Apps > Installed apps, through
                HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\MetaHAN
                whose uninstall command is  MetaHAN.exe --uninstall

The user's data (~/.gpfgen: library, settings, materials) is never removed; the GPU module
(~/.gpfgen/gpu, several GB) is removed with the program.
"""
from __future__ import annotations

import os
import subprocess
import sys

NAME = "Meta HAN"
KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\MetaHAN"
EXE = "MetaHAN.exe"
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def default_folder():
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return os.path.join(base, "Programs", NAME)


def _shell_folder(name):
    """Desktop / Programs folder of the user, wherever Windows put it (OneDrive, ...)."""
    r = subprocess.run(["powershell", "-NoProfile", "-Command", f"[Environment]::GetFolderPath('{name}')"],
                       capture_output=True, text=True, creationflags=NOWIN, timeout=30)
    return r.stdout.strip()


def shortcut_paths():
    programs = _shell_folder("Programs") or os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs")
    desktop = _shell_folder("Desktop") or os.path.join(os.path.expanduser("~"), "Desktop")
    return os.path.join(programs, NAME + ".lnk"), os.path.join(desktop, NAME + ".lnk")


def make_shortcut(lnk, target):
    q = lambda s: "'" + s.replace("'", "''") + "'"
    ps = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut({q(lnk)});$s.TargetPath={q(target)};"
          f"$s.WorkingDirectory={q(os.path.dirname(target))};$s.IconLocation={q(target + ',0')};"
          f"$s.Description='Meta HAN : Hybrid Arrays for Nanophotonics';$s.Save()")
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                       creationflags=NOWIN, timeout=60)
    if r.returncode or not os.path.exists(lnk):
        raise RuntimeError(f"raccourci impossible : {r.stderr.strip()[:200]}")


def registered():
    """The install folder recorded in the registry, or None."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY) as k:
            return winreg.QueryValueEx(k, "InstallLocation")[0]
    except OSError:
        return None


def register(folder, version, size_bytes):
    import winreg
    exe = os.path.join(folder, EXE)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, KEY) as k:
        for name, kind, value in [("DisplayName", winreg.REG_SZ, NAME), ("DisplayVersion", winreg.REG_SZ, version),
                                  ("DisplayIcon", winreg.REG_SZ, exe + ",0"), ("Publisher", winreg.REG_SZ, "Mustafa Yücel"),
                                  ("InstallLocation", winreg.REG_SZ, folder),
                                  ("UninstallString", winreg.REG_SZ, f'"{exe}" --uninstall'),
                                  ("QuietUninstallString", winreg.REG_SZ, f'"{exe}" --uninstall --quiet'),
                                  ("EstimatedSize", winreg.REG_DWORD, int(size_bytes // 1024)),
                                  ("NoModify", winreg.REG_DWORD, 1), ("NoRepair", winreg.REG_DWORD, 1)]:
            winreg.SetValueEx(k, name, 0, kind, value)


def unregister():
    import winreg
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, KEY)
    except OSError:
        pass


def message(text, title=NAME, ask=False):
    """A Windows message box; with ask, True when the user answers Yes."""
    import ctypes
    flags = (0x4 | 0x20) if ask else 0x40            # Yes/No + question, or OK + information
    return ctypes.windll.user32.MessageBoxW(None, text, title, flags | 0x10000) == 6


def uninstall(lang="en", quiet=False):
    """Run by MetaHAN.exe --uninstall: shortcuts, registry entry, GPU module, then the program itself."""
    import shutil
    import gpupack
    fr = lang == "fr"
    if not quiet and not message(
            "Désinstaller Meta HAN ?\n\nVos dessins, votre bibliothèque et vos réglages (dossier .gpfgen) sont "
            "conservés. Le module GPU, s'il est installé, est supprimé." if fr else
            "Uninstall Meta HAN?\n\nYour drawings, library and settings (.gpfgen folder) are kept. "
            "The GPU module, if installed, is removed.", ask=True):
        return False
    for lnk in shortcut_paths():
        try:
            os.remove(lnk)
        except OSError:
            pass
    unregister()
    shutil.rmtree(gpupack.ROOT, ignore_errors=True)
    me = sys.executable if getattr(sys, "frozen", False) else None
    if me and os.path.basename(me).lower() == EXE.lower():
        folder = os.path.dirname(me)
        # a running program cannot delete itself: a hidden command does it once this process has ended
        subprocess.Popen(f'cmd /c ping -n 3 127.0.0.1 >nul & del /f /q "{me}" & del /f /q "{os.path.join(folder, "THIRD_PARTY_LICENSES.txt")}" & rmdir "{folder}"',
                         creationflags=NOWIN | getattr(subprocess, "DETACHED_PROCESS", 0), close_fds=True)
    if not quiet:
        message("Meta HAN a été désinstallé." if fr else "Meta HAN has been uninstalled.")
    return True
