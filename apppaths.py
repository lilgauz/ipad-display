"""Where the host's files are.

Run from the source folder (start.bat), everything lives next to the .py
files, as it always has. Run as the installed desktop app (IPadDisplay.exe,
built by PyInstaller), the program's own files (web/, the .ps1 scripts) are
inside the install folder, which every update replaces, so everything the
host writes (settings, profiles, the PIN, the Wi-Fi certificate, the log,
recordings...) goes to %LOCALAPPDATA%\\iPad Display instead and survives
updates."""
import os
import sys

FROZEN = bool(getattr(sys, "frozen", False))
_SRC = os.path.dirname(os.path.abspath(__file__))

if FROZEN:
    APP_DIR = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    DATA_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "iPad Display")
    os.makedirs(DATA_DIR, exist_ok=True)
else:
    APP_DIR = DATA_DIR = _SRC

try:
    from _version import BUILD, VERSION, COMMIT   # written by the Windows build on GitHub
except Exception:
    BUILD, VERSION, COMMIT = 0, "dev", ""


def app(*parts):
    """A file that ships with the program (read-only)."""
    return os.path.join(APP_DIR, *parts)


def data(*parts):
    """A file the host writes (kept across updates)."""
    return os.path.join(DATA_DIR, *parts)
