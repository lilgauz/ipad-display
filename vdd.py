"""Turn the iPad's virtual screen (Virtual Display Driver) on while the host
runs and off when it stops, including when the window is closed with the X.

Switching a display adapter needs admin rights, so display-setup.bat creates
two scheduled tasks once (as admin, running as SYSTEM) and this module just
starts them. Windows hides SYSTEM tasks from normal programs and refuses to
start them, so display-setup.bat (display-setup.ps1) also lets your account
see and run those two tasks. Without that, nothing changes."""
import atexit
import ctypes
import subprocess
import sys
import threading
import time

TASK_ON = r"iPad Display\Screen on"
TASK_OFF = r"iPad Display\Screen off"
_NO_WINDOW = 0x08000000      # CREATE_NO_WINDOW
_handler_ref = None
_turned_on = False

# Every switch makes Windows add or remove a screen: the taskbar redraws on every
# screen, and Windows' own "do not disturb while duplicating / full screen" rules
# flip with it. So switches are spaced out, and if something keeps asking for
# on/off/on/off (a flaky USB link, a screen Windows can't keep), the host stops
# turning the screen ON for a while and leaves it off.
MIN_GAP = 6.0                # seconds between two switches
FLAP_WINDOW = 120.0          # this many switches inside this many seconds...
FLAP_LIMIT = 6
FLAP_HOLD = 300.0            # ...and turning on is paused for 5 minutes
_lock = threading.RLock()
_switches = []               # monotonic times of recent switches
_hold_until = 0.0


def _log(msg):
    print(f"[screen] {msg}", flush=True)


def _before_switch(wait=True):
    """Space switches MIN_GAP apart and note this one. Call with _lock held."""
    global _hold_until
    now = time.monotonic()
    if wait and _switches and now - _switches[-1] < MIN_GAP:
        time.sleep(MIN_GAP - (now - _switches[-1]))
        now = time.monotonic()
    _switches.append(now)
    del _switches[:-FLAP_LIMIT]
    if len(_switches) >= FLAP_LIMIT and now - _switches[0] < FLAP_WINDOW and now >= _hold_until:
        _hold_until = now + FLAP_HOLD
        _log(f"the iPad screen was switched on and off {len(_switches)} times in "
             f"{now - _switches[0]:.0f} s, so it stays off for {FLAP_HOLD / 60:.0f} minutes. "
             "This usually means the USB-C link keeps dropping, or Windows can't keep the screen.")


def held():
    """Seconds left before the screen may be turned on again (0 if it may)."""
    return max(0.0, _hold_until - time.monotonic())


def _schtasks(*args):
    try:
        return subprocess.run(["schtasks", *args], capture_output=True,
                              timeout=10, creationflags=_NO_WINDOW).returncode == 0
    except Exception:
        return False


def available():
    return sys.platform == "win32" and _schtasks("/query", "/tn", TASK_ON)


def is_on():
    """True if the Virtual Display Driver is enabled (reading this needs no admin)."""
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "(Get-PnpDevice -Class Display | Where-Object FriendlyName -like "
             "'*Virtual Display*' | Select-Object -First 1).Status"],
            capture_output=True, text=True, timeout=15, creationflags=_NO_WINDOW).stdout
        return out.strip().upper() == "OK"
    except Exception:
        return False


def turn_on(count_screens, wait=10.0):
    """Start the 'on' task and wait (up to `wait` s) for a new screen to appear.
    count_screens() returns how many screens Windows currently has.
    Returns "already", "on" or "failed"."""
    with _lock:
        return _turn_on(count_screens, wait)


def _turn_on(count_screens, wait):
    global _turned_on
    _install_off_hooks()
    if is_on():
        _turned_on = True            # still switch it off when the host closes
        return "already"
    if held():
        _log(f"not turning the iPad screen on: paused for another {held():.0f} s after it kept flapping.")
        return "held"
    _before_switch()
    if is_on():                      # something else turned it on while we waited
        _turned_on = True
        return "already"
    before = count_screens()
    if not _schtasks("/run", "/tn", TASK_ON):
        return "failed"
    _turned_on = True
    end = time.time() + wait
    while time.time() < end:
        time.sleep(0.5)
        if count_screens() > before:
            time.sleep(1.0)          # let Windows finish placing it
            return "on"
    return "on" if count_screens() > before else "failed"


def turn_off(force=False, now=False):
    """Turn the screen off if this host turned it on (or always, with force:
    a profile that doesn't use the iPad as a screen, e.g. while gaming).
    now: don't wait out MIN_GAP (the host is quitting)."""
    global _turned_on
    # Quitting doesn't wait behind a switch in progress for long.
    got = _lock.acquire(timeout=2.0) if now else _lock.acquire()
    try:
        if _turned_on or (force and is_on()):
            _before_switch(wait=not now)
            _turned_on = False
            _schtasks("/run", "/tn", TASK_OFF)
    finally:
        if got:
            _lock.release()


def _install_off_hooks():
    """Turn off on normal exit, Ctrl+C, closing the window, log off or shutdown."""
    global _handler_ref
    if _handler_ref is not None:
        return
    atexit.register(lambda: turn_off(now=True))
    HandlerRoutine = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)

    def handler(event):
        # 0 Ctrl+C, 1 Ctrl+Break, 2 window closed, 5 log off, 6 shutdown.
        if event in (2, 5, 6):
            turn_off(now=True)       # the process is killed right after this returns
        return 0                     # let Python's own Ctrl+C handling run too
    _handler_ref = HandlerRoutine(handler)
    ctypes.windll.kernel32.SetConsoleCtrlHandler(_handler_ref, 1)
