"""Things only the installed desktop app (IPadDisplay.exe) does: start with
Windows, run one copy at a time, set up the automatic screen with one admin
prompt, run the self-test and GPU check in a window, and move settings over
from the old start.bat folder the first time it runs."""
import ctypes
import os
import shutil
import subprocess
import sys
from ctypes import wintypes

import apppaths

IS_WINDOWS = sys.platform == "win32"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "iPad Display"
MUTEX = "iPadDisplayHost"         # the installer's AppMutex has the same name
_NO_WINDOW = 0x08000000
_mutex = None


def message(text, title="iPad Display", error=False):
    if IS_WINDOWS:
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x10 if error else 0x40)
    else:
        print(text)


def single_instance():
    """False if another copy of the app is already running."""
    global _mutex
    if not IS_WINDOWS:
        return True
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = wintypes.HANDLE
    _mutex = k32.CreateMutexW(None, False, MUTEX)
    return ctypes.get_last_error() != 183          # ERROR_ALREADY_EXISTS


# ------------------------------------------------------------ start with Windows
def _exe_cmd():
    return f'"{sys.executable}" --background'


def autostart_on():
    if not (IS_WINDOWS and apppaths.FROZEN):
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            v, _ = winreg.QueryValueEx(k, RUN_NAME)
            return bool(v)
    except OSError:
        return False


def set_autostart(on):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, _exe_cmd())
        else:
            try:
                winreg.DeleteValue(k, RUN_NAME)
            except OSError:
                pass


# ------------------------------------------------------------ admin screen setup
class _SEI(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
                ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR),
                ("lpParameters", wintypes.LPCWSTR), ("lpDirectory", wintypes.LPCWSTR),
                ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
                ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY), ("dwHotKey", wintypes.DWORD),
                ("hIcon", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]


def _run_as_admin_and_wait(exe, params):
    """Returns the exit code, or None if the admin prompt was declined."""
    sei = _SEI()
    sei.cbSize = ctypes.sizeof(sei)
    sei.fMask = 0x00000040                      # SEE_MASK_NOCLOSEPROCESS
    sei.lpVerb, sei.lpFile, sei.lpParameters, sei.nShow = "runas", exe, params, 1
    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei)) or not sei.hProcess:
        return None
    ctypes.windll.kernel32.WaitForSingleObject(sei.hProcess, 0xFFFFFFFF)
    code = wintypes.DWORD()
    ctypes.windll.kernel32.GetExitCodeProcess(sei.hProcess, ctypes.byref(code))
    ctypes.windll.kernel32.CloseHandle(sei.hProcess)
    return code.value


def _my_sid():
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                          "[Security.Principal.WindowsIdentity]::GetCurrent().User.Value"],
                         capture_output=True, text=True, timeout=20, creationflags=_NO_WINDOW).stdout
    return out.strip()


def screen_setup():
    """One admin prompt: the two scheduled tasks that switch the iPad's virtual
    screen on and off (same as display-setup.bat). Returns a short result."""
    script = apppaths.app("display-setup.ps1")
    sid = _my_sid()
    cmd = (f"-NoProfile -ExecutionPolicy Bypass -Command \"& '{script}' -UserSid '{sid}'; "
           "if ($?) { schtasks /run /tn 'iPad Display\\Screen off' | Out-Null; Start-Sleep 4; "
           "schtasks /run /tn 'iPad Display\\Screen on' | Out-Null; Start-Sleep 4 }; "
           "Read-Host 'Done. Press Enter to close'\"")
    code = _run_as_admin_and_wait("powershell.exe", cmd)
    if code is None:
        return "cancelled"
    return "ok" if code == 0 else f"failed ({code})"


def screen_gpu(choice):
    """One admin prompt: make 'intel', 'nvidia' or 'auto' draw the iPad's
    virtual screen (vdd-gpu.ps1, same as screen-gpu.bat). For Intel, the app
    is also set to run on the Intel GPU from its next start (Windows only lets
    a program capture a screen on the card it runs on). Returns a short result."""
    import gpus
    script = apppaths.app("vdd-gpu.ps1")
    cmd = (f"-NoProfile -ExecutionPolicy Bypass -Command \"& '{script}' -Gpu {choice}; "
           "$c = [int](-not $?); Read-Host 'Press Enter to close'; exit $c\"")
    code = _run_as_admin_and_wait("powershell.exe", cmd)
    if code is None:
        return "cancelled"
    if code != 0:
        return f"failed ({code})"
    gpus.set_preference("intel" if choice == "intel" else None)
    return "ok"


# ------------------------------------------------------------ self-test, GPU check
def launch_tool(flag):
    """Start '--selftest' or '--gpu-check' as its own process (it opens a window)."""
    args = [sys.executable, flag] if apppaths.FROZEN else \
        [sys.executable, os.path.join(apppaths.APP_DIR, "selftest.py" if flag == "--selftest" else "gpucheck.py")]
    subprocess.Popen(args, cwd=apppaths.DATA_DIR, creationflags=0x00000010)   # CREATE_NEW_CONSOLE


def attach_console():
    """The app has no window of its own: give a tool run (--selftest) one."""
    if not IS_WINDOWS:
        return
    ctypes.windll.kernel32.AllocConsole()
    sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)
    sys.stderr = sys.stdout
    sys.stdin = open("CONIN$", "r", encoding="utf-8", errors="replace")


# ------------------------------------------------------------ first run: move in
_KEEP = ["config.json", "profiles.json", "settings.json", "pins.json", "snippets.json",
         "tls", "callouts", "lab", "inbox"]


def _old_folder():
    """The start.bat folder, from the old auto-start shortcut, if there is one."""
    lnk = os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs\Startup",
                       "iPad Display host.lnk")
    if not os.path.exists(lnk):
        return None, None
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                              f"(New-Object -ComObject WScript.Shell).CreateShortcut('{lnk}').WorkingDirectory"],
                             capture_output=True, text=True, timeout=20, creationflags=_NO_WINDOW).stdout.strip()
    except Exception:
        out = ""
    return lnk, (out if out and os.path.isdir(out) else None)


def migrate():
    """Once: copy settings from the old folder, stop the old background host
    (it holds the port) and remove its auto-start shortcut."""
    mark = apppaths.data(".moved-in")
    if not (IS_WINDOWS and apppaths.FROZEN) or os.path.exists(mark):
        return
    lnk, old = _old_folder()
    notes = []
    if old:
        for name in _KEEP:
            src, dst = os.path.join(old, name), apppaths.data(name)
            if os.path.exists(src) and not os.path.exists(dst):
                try:
                    (shutil.copytree if os.path.isdir(src) else shutil.copy2)(src, dst)
                    notes.append(name)
                except Exception as e:
                    print(f"[app] couldn't copy {name} from {old}: {e}", flush=True)
        print(f"[app] moved settings in from {old}: {', '.join(notes) or 'nothing to copy'}", flush=True)
    # The old host, if it's running in the background, holds the port.
    try:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                        "Get-CimInstance Win32_Process -Filter \"Name = 'pythonw.exe' or Name = 'python.exe'\" | "
                        "Where-Object { $_.CommandLine -like '*server.py*' } | "
                        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"],
                       capture_output=True, timeout=30, creationflags=_NO_WINDOW)
    except Exception:
        pass
    if lnk:
        try:
            os.remove(lnk)
            print("[app] removed the old start.bat auto-start shortcut", flush=True)
        except OSError:
            pass
    with open(mark, "w") as f:
        f.write(old or "")
