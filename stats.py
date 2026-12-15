"""Live numbers for the iPad's tiles: CPU and RAM use (from Windows), the
NVIDIA GPU's load, temperature, power and memory (from NVIDIA's driver, the
same place the NVIDIA app's overlay gets them), game FPS and CPU temperature
(from Intel PresentMon's service; LibreHardwareMonitor fills in the CPU
temperature on PCs where PresentMon can't read it), and what's playing (title,
artist, album art) from Windows' media controls.

Everything is read only while an iPad is showing a tile (it asks every second
or two); a minute after the last ask the readers go quiet again."""
import ctypes
import json
import ntpath
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from collections import deque

IS_WINDOWS = sys.platform == "win32"
import apppaths
HERE = apppaths.DATA_DIR
ART_PATH = os.path.join(HERE, ".nowplaying-art")
_NO_WINDOW = 0x08000000 if IS_WINDOWS else 0
IDLE_AFTER = 60.0

_lock = threading.Lock()
data = {"cpu": {"load": None, "temp": None}, "ram": {"used": None, "total": None},
        "gpu": None, "media": None, "fps": None}
_asked = {"temp": 0.0, "fps": 0.0}               # when a tile last needed these
history = {"cpu": deque(maxlen=60), "gpu": deque(maxlen=60), "fps": deque(maxlen=60)}
_last_ask = 0.0
_threads = {}
_started = {}
RETRY_AFTER = 30.0                # a reader that stopped early (no NVIDIA GPU...) waits this long


# ---------------------------------------------------------------- CPU and RAM
class _FILETIME(ctypes.Structure):
    _fields_ = [("lo", ctypes.c_uint32), ("hi", ctypes.c_uint32)]


class _MEMSTAT(ctypes.Structure):
    _fields_ = [("len", ctypes.c_uint32), ("load", ctypes.c_uint32), ("total", ctypes.c_uint64),
                ("avail", ctypes.c_uint64), ("tpage", ctypes.c_uint64), ("apage", ctypes.c_uint64),
                ("tvirt", ctypes.c_uint64), ("avirt", ctypes.c_uint64), ("aext", ctypes.c_uint64)]


def _ft(f):
    return (f.hi << 32) | f.lo


def _cpu_times():
    if IS_WINDOWS:
        idle, kern, user = _FILETIME(), _FILETIME(), _FILETIME()
        ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kern), ctypes.byref(user))
        return _ft(idle), _ft(kern) + _ft(user)          # kernel time includes idle
    with open("/proc/stat") as f:                         # Linux (for testing)
        v = [int(x) for x in f.readline().split()[1:]]
    return v[3] + v[4], sum(v)


def _ram():
    if IS_WINDOWS:
        m = _MEMSTAT(len=ctypes.sizeof(_MEMSTAT))
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return m.total - m.avail, m.total
    info = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":")
            info[k] = int(v.split()[0]) * 1024
    return info["MemTotal"] - info.get("MemAvailable", 0), info["MemTotal"]


def _cpu_loop():
    prev = _cpu_times()
    while time.time() - _last_ask < IDLE_AFTER:
        time.sleep(1.0)
        cur = _cpu_times()
        di, dt = cur[0] - prev[0], cur[1] - prev[1]
        prev = cur
        load = round(100 * (1 - di / dt), 1) if dt > 0 else None
        used, total = _ram()
        with _lock:
            data["cpu"]["load"] = load
            data["ram"] = {"used": used, "total": total}
            if load is not None:
                history["cpu"].append(load)


# ---------------------------------------------------------------- GPU (NVIDIA)
def _nvidia_smi():
    p = shutil.which("nvidia-smi")
    if not p and IS_WINDOWS:
        p = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvidia-smi.exe")
    return p if p and os.path.exists(p) else None


class _Util(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


class _Mem(ctypes.Structure):
    _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]


def _nvml():
    """NVIDIA's own monitoring library, the one nvidia-smi uses, loaded once.
    Asking it costs microseconds; starting nvidia-smi every 2 s cost a new
    process each time. Returns a read() function, or None."""
    names = ["nvml.dll", os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"),
                                      "NVIDIA Corporation", "NVSMI", "nvml.dll")] if IS_WINDOWS \
        else ["libnvidia-ml.so.1"]
    lib = None
    for n in names:
        try:
            lib = ctypes.CDLL(n)
            break
        except OSError:
            continue
    if lib is None or lib.nvmlInit_v2() != 0:
        return None
    dev = ctypes.c_void_p()
    if lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(dev)) != 0:
        return None
    buf = ctypes.create_string_buffer(96)
    name = buf.value.decode(errors="replace") if lib.nvmlDeviceGetName(dev, buf, 96) == 0 else "NVIDIA GPU"

    def read():
        u, m, t, pw = _Util(), _Mem(), ctypes.c_uint(), ctypes.c_uint()
        ok = lambda r: r == 0          # noqa: E731
        return {"name": name,
                "load": float(u.gpu) if ok(lib.nvmlDeviceGetUtilizationRates(dev, ctypes.byref(u))) else None,
                "temp": float(t.value) if ok(lib.nvmlDeviceGetTemperature(dev, 0, ctypes.byref(t))) else None,
                "mem_used": round(m.used / 2**20) if ok(lib.nvmlDeviceGetMemoryInfo(dev, ctypes.byref(m))) else None,
                "mem_total": round(m.total / 2**20) if m.total else None,
                "power": round(pw.value / 1000, 1) if ok(lib.nvmlDeviceGetPowerUsage(dev, ctypes.byref(pw))) else None}
    read()
    return read


def _gpu_loop():
    try:
        nvml = _nvml()
    except Exception:
        nvml = None
    if nvml is not None:
        while time.time() - _last_ask < IDLE_AFTER:
            try:
                g = nvml()
                with _lock:
                    data["gpu"] = g
                    if g["load"] is not None:
                        history["gpu"].append(g["load"])
            except Exception:
                pass
            time.sleep(2.0)
        return
    exe = _nvidia_smi()
    if not exe:
        return
    q = "name,utilization.gpu,temperature.gpu,memory.used,memory.total,power.draw"
    while time.time() - _last_ask < IDLE_AFTER:
        try:
            out = subprocess.run([exe, f"--query-gpu={q}", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=5,
                                 creationflags=_NO_WINDOW).stdout.strip().splitlines()[0]
            name, load, temp, mu, mt, pw = [x.strip() for x in out.split(",")]
            num = lambda x: float(x) if x.replace(".", "", 1).isdigit() else None   # noqa: E731
            g = {"name": name, "load": num(load), "temp": num(temp), "mem_used": num(mu),
                 "mem_total": num(mt), "power": num(pw)}
            with _lock:
                data["gpu"] = g
                if g["load"] is not None:
                    history["gpu"].append(g["load"])
        except Exception:
            pass
        time.sleep(2.0)


# ---------------------------------------------------------------- game FPS and CPU temperature (Intel PresentMon)
# The NVIDIA app keeps its overlay numbers to itself (no API, log or shared
# memory), so FPS and CPU temperature come from Intel PresentMon's service
# instead: free and open source, and it measures frames the same way NVIDIA's
# own FrameView does. Its API DLL is installed with the service; the path is
# in the registry. Numbers below are from PresentMonAPI.h (API 3.x, v2.6.0).
PM_REG_KEY, PM_REG_VALUE = r"SOFTWARE\INTEL\PresentMon\Service", "sharedMiddlewarePath"
PM_METRIC_PRESENTED_FPS = 12
PM_METRIC_CPU_TEMPERATURE = 59
PM_STAT_AVG = 1
PM_UNIVERSAL_DEVICE, PM_SYSTEM_DEVICE = 0, 65536
PM_STATUS_ALREADY_TRACKING = 7
PM_WINDOW_MS, PM_OFFSET_MS = 1000.0, 1000.0     # average the last second, a second back (ETW arrives late)


class _PMQ(ctypes.Structure):          # PM_QUERY_ELEMENT
    _fields_ = [("metric", ctypes.c_int), ("stat", ctypes.c_int), ("deviceId", ctypes.c_uint32),
                ("arrayIndex", ctypes.c_uint32), ("dataOffset", ctypes.c_uint64), ("dataSize", ctypes.c_uint64)]


class _PMVersion(ctypes.Structure):    # PM_VERSION
    _fields_ = [("major", ctypes.c_uint16), ("minor", ctypes.c_uint16), ("patch", ctypes.c_uint16),
                ("tag", ctypes.c_char * 22), ("hash", ctypes.c_char * 8), ("config", ctypes.c_char * 4)]


def _pm_dll_path():
    import winreg
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, PM_REG_KEY) as k:
        return winreg.QueryValueEx(k, PM_REG_VALUE)[0]


def blob_double(blob, q):
    """The number a query element wrote into a poll blob, or None when there is none."""
    import math
    import struct
    if q.dataSize < 8 or q.dataOffset + 8 > len(blob):
        return None
    v, = struct.unpack_from("<d", blob, q.dataOffset)
    return v if math.isfinite(v) else None


class PresentMon:
    """A session with the PresentMon service. Raises if it isn't installed or running."""

    def __init__(self, dll_path=None):
        self.lib = lib = ctypes.CDLL(dll_path or _pm_dll_path())
        v = _PMVersion()
        if lib.pmGetApiVersion(ctypes.byref(v)) != 0 or v.major != 3:
            raise RuntimeError(f"PresentMon API {v.major}.{v.minor} not supported (needs 3.x)")
        self.version = f"{v.major}.{v.minor}.{v.patch}"
        h = ctypes.c_void_p()
        if lib.pmOpenSession(ctypes.byref(h)) != 0:
            raise RuntimeError("PresentMon service isn't running")
        self.h = h
        lib.pmSetTelemetryPollingPeriod(h, 0, 1000)    # sensors once a second, not 60 times
        self.tracked = 0
        self.fps_q = self._query(PM_METRIC_PRESENTED_FPS, PM_UNIVERSAL_DEVICE)
        self.temp_q = self._query(PM_METRIC_CPU_TEMPERATURE, PM_SYSTEM_DEVICE)   # None if this PC has none

    def _query(self, metric, device):
        el = (_PMQ * 1)(_PMQ(metric=metric, stat=PM_STAT_AVG, deviceId=device))
        q = ctypes.c_void_p()
        if self.lib.pmRegisterDynamicQuery(self.h, ctypes.byref(q), el, ctypes.c_uint64(1),
                                           ctypes.c_double(PM_WINDOW_MS),
                                           ctypes.c_double(PM_OFFSET_MS if device == PM_UNIVERSAL_DEVICE else 0.0)) != 0:
            return None
        return q, el[0], ctypes.create_string_buffer(int(el[0].dataOffset + el[0].dataSize) or 8)

    def _poll(self, query, pid):
        q, el, blob = query
        n = ctypes.c_uint32(1)
        r = self.lib.pmPollDynamicQuery(q, ctypes.c_uint32(pid), blob, ctypes.byref(n))
        if r != 0:
            raise RuntimeError(f"PresentMon poll failed ({r})")
        return blob_double(blob.raw, el) if n.value else None

    def cpu_temp(self):
        return None if self.temp_q is None else self._poll(self.temp_q, 0)

    def track(self, pid):
        """Watch only `pid`'s frames (0 = none), so the service traces nothing else."""
        if pid == self.tracked:
            return
        if self.tracked:
            self.lib.pmStopTrackingProcess(self.h, ctypes.c_uint32(self.tracked))
        self.tracked = 0
        if pid and self.lib.pmStartTrackingProcess(self.h, ctypes.c_uint32(pid)) in (0, PM_STATUS_ALREADY_TRACKING):
            self.tracked = pid

    def fps(self):
        if not self.tracked or self.fps_q is None:
            return None
        v = self._poll(self.fps_q, self.tracked)
        return v if v and v > 0 else None

    def close(self):
        try:
            self.track(0)
            for qq in (self.fps_q, self.temp_q):
                if qq is not None:
                    self.lib.pmFreeDynamicQuery(qq[0])
            self.lib.pmCloseSession(self.h)
        except Exception:
            pass


def _lhm_cpu_temp():
    """LibreHardwareMonitor's web server (Options > Remote Web Server, port 8085),
    for PCs where PresentMon can't read the CPU's temperature."""
    def walk(node, out):
        if node.get("Type") == "Temperature" or "°C" in str(node.get("Value", "")):
            out.append((node.get("Text", ""), node.get("Value", "")))
        for c in node.get("Children", []):
            walk(c, out)
    with urllib.request.urlopen("http://127.0.0.1:8085/data.json", timeout=1.5) as r:
        tree = json.load(r)
    temps = []
    walk(tree, temps)
    pick = next((v for t, v in temps if "package" in t.lower() or "tctl" in t.lower()), None)
    return float(str(pick).replace("°C", "").replace(",", ".").strip()) if pick else None


def _front_pid():
    user32 = ctypes.windll.user32
    pid = ctypes.c_uint32()
    user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(pid))
    return pid.value


def _exe_name(pid):
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    h = k32.OpenProcess(0x1000, False, pid)             # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf, n = ctypes.create_unicode_buffer(520), ctypes.c_uint32(520)
        ok = k32.QueryFullProcessImageNameW(ctypes.c_void_p(h), 0, buf, ctypes.byref(n))
        return ntpath.basename(buf.value) if ok else ""
    finally:
        k32.CloseHandle(h)


def _pm_loop():
    """FPS of the app in front and the CPU's temperature, once a second, only
    for the tiles being shown. Frames are traced only while the FPS tile is up."""
    if not IS_WINDOWS:
        return
    pm, pm_next, lhm_next, names = None, 0.0, 0.0, {}
    me = os.getpid()
    try:
        while time.time() - _last_ask < IDLE_AFTER:
            now = time.time()
            if pm is None and now >= pm_next:
                try:
                    pm = PresentMon()
                except Exception:
                    pm, pm_next = None, now + 10.0       # not installed or stopped: look again now and then
            want_temp = now - _asked["temp"] < IDLE_AFTER
            want_fps = now - _asked["fps"] < IDLE_AFTER
            try:
                if want_temp:
                    t = pm.cpu_temp() if pm else None
                    if t is not None:
                        with _lock:
                            data["cpu"]["temp"], data["cpu"]["temp_src"] = round(t, 1), "presentmon"
                    elif now >= lhm_next:
                        try:
                            v = _lhm_cpu_temp()
                        except Exception:
                            v, lhm_next = None, now + 10.0
                        with _lock:
                            data["cpu"]["temp"], data["cpu"]["temp_src"] = v, ("lhm" if v is not None else None)
                if pm is None:
                    if want_fps:
                        with _lock:
                            data["fps"] = {"missing": True}
                elif want_fps:
                    pid = _front_pid()
                    pm.track(0 if pid == me else pid)
                    f = pm.fps()
                    e = None
                    if f:
                        if pid not in names:
                            names[pid] = _exe_name(pid)
                        e = {"fps": round(f, 1), "frametime_ms": round(1000.0 / f, 2), "app": names[pid], "pid": pid}
                    with _lock:
                        data["fps"] = e
                        if e:
                            history["fps"].append(e["fps"])
                else:
                    pm.track(0)
            except Exception:
                if pm is not None:                       # the service went away: start over
                    pm.close()
                pm, pm_next = None, now + 10.0
            time.sleep(1.0)
    finally:
        if pm is not None:
            pm.close()


# ---------------------------------------------------------------- now playing
def _media_loop():
    if not IS_WINDOWS:
        return
    script = apppaths.app("nowplaying.ps1")
    proc = subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                             "-File", script, "-Art", ART_PATH],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                            encoding="utf-8", errors="replace", creationflags=_NO_WINDOW)
    try:
        for line in proc.stdout:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                m = json.loads(line)
            except ValueError:
                continue
            with _lock:
                data["media"] = m if m.get("title") else None
            if time.time() - _last_ask > IDLE_AFTER:
                break
    finally:
        proc.kill()


# ---------------------------------------------------------------- public
def _ensure(name, fn):
    t = _threads.get(name)
    if t is not None and t.is_alive():
        return
    if time.time() - _started.get(name, 0) < RETRY_AFTER:
        return                    # it just gave up (nothing to read): don't respawn it every second
    _started[name] = time.time()
    t = threading.Thread(target=fn, daemon=True, name=f"stats-{name}")
    _threads[name] = t
    t.start()


READERS = {"cpu": (("cpu", _cpu_loop), ("pm", _pm_loop)), "ram": (("cpu", _cpu_loop),),
           "gpu": (("gpu", _gpu_loop),), "media": (("media", _media_loop),), "fps": (("pm", _pm_loop),)}


def snapshot(want=("cpu", "ram", "gpu", "media")):
    """Called on every ask from the iPad: start the readers the shown tiles
    need and return the numbers."""
    global _last_ask
    _last_ask = now = time.time()
    if "cpu" in want:
        _asked["temp"] = now
    if "fps" in want:
        _asked["fps"] = now
    for w in want:
        for name, fn in READERS.get(w, ()):
            _ensure(name, fn)
    with _lock:
        out = json.loads(json.dumps(data))
        if out["gpu"] is not None and out["gpu"].get("temp") is not None:
            out["gpu"]["temp_src"] = "nvidia"
        out["history"] = {k: list(v) for k, v in history.items()}
    return out


def art():
    """Bytes and type of the current album art, or None."""
    try:
        with open(ART_PATH, "rb") as f:
            b = f.read()
        return b, ("image/png" if b[:4] == b"\x89PNG" else "image/jpeg")
    except OSError:
        return None
