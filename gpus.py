"""Which graphics card draws the iPad's virtual screen, and keeping the rest of
the host on that same card.

On a laptop with an Intel GPU and an NVIDIA one, the Virtual Display Driver
picks the card with the most video memory (the NVIDIA one) unless its
settings file names another. With the laptop screen and two monitors already
on the NVIDIA card, the iPad's screen can run on the Intel one instead
(screen-gpu.bat or the tray menu sets that). The host then has to follow:

  - capture the screen on the card that draws it (it already does: DXGI
    lists each screen under its card),
  - encode video on that same card (Intel Quick Sync), so frames don't go
    across to the NVIDIA card and the NVIDIA card stays free for games,
  - run the host process on that card. On a laptop with two GPUs Windows
    refuses screen capture (DXGI_ERROR_UNSUPPORTED) of a screen on one card
    to a program Windows put on the other one; the per-program "Graphics
    preference" (Settings > System > Display > Graphics) decides that, and is
    what set_preference() writes for the host's own .exe."""
import os
import re
import sys

IS_WINDOWS = sys.platform == "win32"
VENDORS = {0x8086: "intel", 0x10DE: "nvidia", 0x1002: "amd", 0x1414: "microsoft"}
NAMES = {"intel": "Intel", "nvidia": "NVIDIA", "amd": "AMD", "microsoft": "Microsoft"}


def vendor(vendor_id):
    return VENDORS.get(int(vendor_id or 0), "other")


# ------------------------------------------------------------------ VDD settings
def settings_path():
    """The Virtual Display Driver's vdd_settings.xml (its VDDPATH, else C:\\VirtualDisplayDriver)."""
    folder = r"C:\VirtualDisplayDriver"
    if IS_WINDOWS:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\MikeTheTech\VirtualDisplayDriver") as k:
                folder = winreg.QueryValueEx(k, "VDDPATH")[0] or folder
        except OSError:
            pass
    return os.path.join(folder, "vdd_settings.xml")


_GPU_TAG = re.compile(r"<gpu>\s*<friendlyname>(.*?)</friendlyname>", re.S | re.I)


def vdd_gpu():
    """The card named in the driver's settings ('' or 'default' = the one with
    the most video memory), or None if the file can't be read."""
    try:
        with open(settings_path(), encoding="utf-8-sig", errors="replace") as f:
            m = _GPU_TAG.search(f.read())
    except OSError:
        return None
    return m.group(1).strip() if m else ""


def vdd_gpu_vendor():
    """'intel', 'nvidia', 'amd', or None (automatic / unknown)."""
    name = (vdd_gpu() or "").lower()
    if not name or name == "default":
        return None
    for key in ("intel", "nvidia", "amd", "radeon"):
        if key in name:
            return "amd" if key == "radeon" else key
    return None


# ------------------------------------------------------------------ GPU preference
_PREF_KEY = r"Software\Microsoft\DirectX\UserGpuPreferences"


def _exe():
    return os.path.abspath(sys.executable)


def preference():
    """This program's Graphics preference (0 = let Windows decide, 1 = power
    saving, 2 = high performance), or None off Windows."""
    if not IS_WINDOWS:
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _PREF_KEY) as k:
            val = winreg.QueryValueEx(k, _exe())[0]
    except OSError:
        return 0
    m = re.search(r"GpuPreference=(\d)", str(val))
    return int(m.group(1)) if m else 0


def set_preference(vend):
    """Run this program on the Intel card from its next start when the iPad's
    screen is drawn there (Windows reads it when a program starts), and go
    back to "let Windows decide" when it isn't. Only this .exe's own entry
    changes; no admin needed. Returns True if it changed."""
    if not IS_WINDOWS:
        return False
    cur = preference()
    try:
        import winreg
        if vend == "intel":
            if cur == 1:
                return False
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _PREF_KEY) as k:
                winreg.SetValueEx(k, _exe(), 0, winreg.REG_SZ, "GpuPreference=1;")
            return True
        if cur == 1:                      # set by us for an Intel screen that's now on another card
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _PREF_KEY, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, _exe())
            return True
    except OSError:
        pass
    return False


def hybrid(factory_devices):
    """True if both an integrated (Intel) card and another real card are present."""
    vs = {vendor(d.desc.VendorId) for d in factory_devices}
    return "intel" in vs and bool(vs & {"nvidia", "amd"})
