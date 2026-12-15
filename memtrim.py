"""Keep the host small while it only waits for the iPad.

Once nothing has been streamed for a minute, the host hands the memory it
isn't using back to Windows (EmptyWorkingSet): Task Manager's figure drops
to what the waiting host really needs. Nothing is trimmed while the iPad
shows the screen or uses the buttons, so streaming is never slowed; the
first frame after a long idle may fault a few pages back in (a few ms).

Also logs the host's memory now and then, so host.log shows the effect."""
import ctypes
import gc
import sys
import threading
import time

IS_WINDOWS = sys.platform == "win32"
IDLE_SECS = 60.0              # quiet this long before trimming
CHECK_SECS = 15.0


class _PMC(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t)]


_K32 = _PSAPI = None


def _api():
    """kernel32/psapi with real 64-bit handle types. (Without these, ctypes
    passes GetCurrentProcess()'s -1 as a 32-bit int, Windows sees a bad
    handle, and both reading and trimming silently did nothing.)"""
    global _K32, _PSAPI
    if _K32 is None:
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32")
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.GetCurrentProcess.argtypes = []
        ps = ctypes.WinDLL("psapi")
        ps.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PMC), wintypes.DWORD]
        ps.GetProcessMemoryInfo.restype = wintypes.BOOL
        ps.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
        ps.EmptyWorkingSet.restype = wintypes.BOOL
        _K32, _PSAPI = k32, ps
    return _K32, _PSAPI


def usage():
    """(working set MB, private/commit MB), or (0, 0) off Windows."""
    if not IS_WINDOWS:
        return 0.0, 0.0
    try:
        k32, ps = _api()
        pmc = _PMC()
        pmc.cb = ctypes.sizeof(pmc)
        if ps.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
            return pmc.WorkingSetSize / 2**20, pmc.PrivateUsage / 2**20
    except Exception:
        pass
    return 0.0, 0.0


def trim():
    """Give unused memory back to Windows. Returns (before MB, after MB)."""
    before = usage()[0]
    gc.collect()
    if IS_WINDOWS:
        try:
            k32, ps = _api()
            ps.EmptyWorkingSet(k32.GetCurrentProcess())
        except Exception:
            pass
    return before, usage()[0]


def start(busy):
    """busy() -> True while an iPad is streaming or using the buttons."""
    if not IS_WINDOWS:
        return

    def watch():
        quiet_since, trimmed = time.monotonic(), False
        started, next_log = time.monotonic(), time.monotonic() + 30
        while True:
            time.sleep(CHECK_SECS)
            try:
                if time.monotonic() >= next_log:          # a line now and then, so host.log shows the footprint
                    ws, pv = usage()
                    what = "streaming" if busy() else "waiting"
                    print(f"[memory] {ws:.0f} MB in use, {pv:.0f} MB reserved ({what}, "
                          f"{(time.monotonic() - started) / 60:.0f} min after start)", flush=True)
                    next_log = time.monotonic() + 600
                if busy():
                    quiet_since, trimmed = time.monotonic(), False
                    continue
                if not trimmed and time.monotonic() - quiet_since >= IDLE_SECS:
                    trimmed = True
                    b, a = trim()
                    print(f"[memory] idle: {b:.0f} MB -> {a:.0f} MB in use "
                          f"({usage()[1]:.0f} MB reserved)", flush=True)
            except Exception:
                pass
    threading.Thread(target=watch, daemon=True, name="memtrim").start()
