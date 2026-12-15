# PyInstaller recipe for IPadDisplay.exe (one folder, no console window).
# The Windows workflow runs:  pyinstaller packaging/ipad-display.spec
# A one-folder build starts as fast as plain Python and adds nothing while
# running (a one-file build would unpack itself to %TEMP% on every start).
import os

from PyInstaller.utils.hooks import collect_data_files, copy_metadata

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))  # noqa: F821 (SPECPATH comes from PyInstaller)

datas = [
    (os.path.join(ROOT, "web"), "web"),
    (os.path.join(ROOT, "nowplaying.ps1"), "."),
    (os.path.join(ROOT, "vdd.ps1"), "."),
    (os.path.join(ROOT, "display-setup.ps1"), "."),
    (os.path.join(ROOT, "vdd-gpu.ps1"), "."),
]
binaries = []
_ipdenc = os.path.join(ROOT, "native", "ipdenc.exe")      # built by the workflow just before this
if os.path.exists(_ipdenc):
    binaries.append((_ipdenc, "."))
datas += collect_data_files("soundcard")          # its C headers, read at run time
for pkg in ("aiohttp", "mss", "numpy", "pillow", "simplejpeg", "dxcam", "av", "soundcard", "pystray"):
    try:
        datas += copy_metadata(pkg)               # the self-test lists package versions
    except Exception:
        pass

hidden = ["memprofile", "server", "selftest", "gpucheck", "tray", "vdd", "usb_bridge", "updater", "memtrim",
          "desktop", "pystray._win32", "dxcam", "av", "soundcard", "cryptography", "sympy", "tzdata"]

a = Analysis(  # noqa: F821
    [os.path.join(ROOT, "app.py")],
    pathex=[ROOT],
    datas=datas,
    binaries=binaries,
    hiddenimports=hidden,
    excludes=["matplotlib", "pytest", "IPython", "pandas", "scipy", "PyQt5", "PySide6"],
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821
exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="IPadDisplay",
    icon=os.path.join(SPECPATH, "icon.ico"),  # noqa: F821
    console=False,
    upx=False,
    version=os.path.join(SPECPATH, "version_info.txt") if os.path.exists(os.path.join(SPECPATH, "version_info.txt")) else None,  # noqa: F821
)
coll = COLLECT(exe, a.binaries, a.datas, name="IPadDisplay", upx=False)  # noqa: F821
