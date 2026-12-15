"""Live numbers for the iPad's tiles: CPU and RAM use, the NVIDIA GPU's load,
CPU and GPU temperature and game FPS from the RivaTuner / MSI Afterburner pair
(the same numbers its in-game overlay shows; LibreHardwareMonitor fills in
the CPU temperature when Afterburner isn't running). The GPU temperature comes
from NVIDIA's driver, like the NVIDIA app's overlay, and Afterburner's only
when the driver has none. What's playing (title, artist, album art) comes from
Windows' media controls.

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
_rt = {"cpu": None, "gpu": None, "at": 0.0}     # temperatures from Afterburner (what RivaTuner shows)
RT_FRESH = 6.0                                   # older than this: Afterburner stopped, use the fallback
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


# ---------------------------------------------------------------- temperatures (RivaTuner)
MAHM_SIG = 0x4D41484D              # 'MAHM': MSI Afterburner's hardware monitoring shared memory
_SRC_GPU_TEMP, _SRC_CPU_TEMP = 0x00, 0x80


def parse_mahm(buf):
    """CPU and GPU temperature from MSI Afterburner's shared memory: the
    numbers RivaTuner's overlay draws (Afterburner is what feeds RivaTuner
    its sensors). Returns {"cpu": C or None, "gpu": C or None} or None."""
    import struct
    if len(buf) < 32:
        return None
    sig, ver, hsize, n, esize = struct.unpack_from("<5I", buf, 0)
    if sig != MAHM_SIG or esize < 1324 or hsize < 20:
        return None
    gpu, cpu_pkg, cpu_cores = None, None, []
    for i in range(min(n, 512)):
        off = hsize + i * esize
        if off + 1324 > len(buf):
            break
        val, = struct.unpack_from("<f", buf, off + 1300)
        gpu_i, src = struct.unpack_from("<2I", buf, off + 1316)
        if not (-50.0 < val < 200.0):          # FLT_MAX means "no reading"
            continue
        if src == _SRC_GPU_TEMP and gpu_i == 0 and gpu is None:
            gpu = val
        elif src == _SRC_CPU_TEMP:
            name = buf[off: off + 260].split(b"\0", 1)[0].decode("latin-1").strip().lower()
            if name == "cpu temperature":    # package / hottest, when Afterburner shows one
                cpu_pkg = val
            else:
                cpu_cores.append(val)         # "CPU1 temperature", "CPU2 ..."
    cpu = cpu_pkg if cpu_pkg is not None else (max(cpu_cores) if cpu_cores else None)
    return {"cpu": None if cpu is None else round(cpu, 1), "gpu": None if gpu is None else round(gpu, 1)}


def _read_shared(name, head_fmt_len, size_of):
    """Read-only view of a named shared memory block, or None if nobody made it."""
    k32 = ctypes.windll.kernel32
    k32.OpenFileMappingW.restype = ctypes.c_void_p
    k32.MapViewOfFile.restype = ctypes.c_void_p
    k32.MapViewOfFile.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_size_t]
    k32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    h = k32.OpenFileMappingW(0x0004, False, name)              # FILE_MAP_READ
    if not h:
        return None
    try:
        view = k32.MapViewOfFile(h, 0x0004, 0, 0, 0)
        if not view:
            return None
        try:
            head = ctypes.string_at(view, head_fmt_len)
            return ctypes.string_at(view, min(size_of(head), 8 << 20))
        finally:
            k32.UnmapViewOfFile(view)
    finally:
        k32.CloseHandle(h)


def _mahm_size(head):
    import struct
    _, _, hsize, n, esize, _, ng, gsize = struct.unpack("<8I", head)
    return hsize + n * esize + ng * gsize


def _lhm_cpu_temp():
    """LibreHardwareMonitor's web server (Options > Remote Web Server, port 8085)."""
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


def _cpu_temp_loop():
    """Temperatures from Afterburner/RivaTuner every 2 s. Only when that has no
    CPU temperature is LibreHardwareMonitor asked instead."""
    lhm_next = 0.0
    while time.time() - _last_ask < IDLE_AFTER:
        t = None
        if IS_WINDOWS:
            try:
                buf = _read_shared("MAHMSharedMemory", 32, _mahm_size)
                t = parse_mahm(buf) if buf else None
            except Exception:
                t = None
        now = time.time()
        with _lock:
            if t:
                _rt.update(cpu=t["cpu"], gpu=t["gpu"], at=now)
            if t and t["cpu"] is not None:
                data["cpu"]["temp"], data["cpu"]["temp_src"] = t["cpu"], "rtss"
        if (not t or t["cpu"] is None) and now >= lhm_next:
            try:
                v = _lhm_cpu_temp()
                with _lock:
                    data["cpu"]["temp"], data["cpu"]["temp_src"] = v, "lhm"
            except Exception:
                lhm_next = now + 10.0          # not running: look again now and then
        time.sleep(2.0)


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


# ---------------------------------------------------------------- game FPS (RivaTuner)
RTSS_SIG = 0x52545353              # 'RTSS'


def parse_rtss(buf, pid=None):
    """FPS of the game from RivaTuner Statistics Server's shared memory
    (installed with MSI Afterburner; no admin rights needed). Picks the
    entry for `pid` (the app in front) or the busiest one.
    Returns {fps, frametime_ms, app} or None."""
    import struct
    if len(buf) < 32:
        return None
    sig, ver, esize, aoff, acount = struct.unpack_from("<5I", buf, 0)
    if sig != RTSS_SIG or esize < 284 or ver < 0x00020000:
        return None
    best = None
    for i in range(min(acount, 256)):
        off = aoff + i * esize
        if off + 284 > len(buf):
            break
        epid = struct.unpack_from("<I", buf, off)[0]
        if not epid:
            continue
        name = buf[off + 4: off + 264].split(b"\0", 1)[0].decode("mbcs" if IS_WINDOWS else "latin-1", "replace")
        flags, t0, t1, frames, ftime = struct.unpack_from("<5I", buf, off + 264)
        if t1 <= t0 or not frames:
            continue
        e = {"fps": round(1000.0 * frames / (t1 - t0), 1), "frametime_ms": round(ftime / 1000.0, 2),
             "app": ntpath.basename(name), "pid": epid}
        if pid is not None and epid == pid:
            return e
        if best is None or e["fps"] > best["fps"]:
            best = e
    return best


def _front_pid():
    user32 = ctypes.windll.user32
    pid = ctypes.c_uint32()
    user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(pid))
    return pid.value


def _rtss_size(head):
    import struct
    _, _, esize, aoff, acount = struct.unpack("<5I", head)
    return aoff + esize * min(acount, 256)


def _fps_loop():
    if not IS_WINDOWS:
        return
    while time.time() - _last_ask < IDLE_AFTER:
        try:
            buf = _read_shared("RTSSSharedMemoryV2", 20, _rtss_size)
        except Exception:
            buf = None
        if buf is None:
            with _lock:
                data["fps"] = {"missing": True}
            time.sleep(5.0)                    # RivaTuner isn't running: look again now and then
            continue
        try:
            e = parse_rtss(buf, _front_pid())
        except Exception:
            e = None
        with _lock:
            data["fps"] = e
            if e:
                history["fps"].append(e["fps"])
        time.sleep(1.0)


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


READERS = {"cpu": (("cpu", _cpu_loop), ("temp", _cpu_temp_loop)), "ram": (("cpu", _cpu_loop),),
           "gpu": (("gpu", _gpu_loop), ("temp", _cpu_temp_loop)), "media": (("media", _media_loop),), "fps": (("fps", _fps_loop),)}


def snapshot(want=("cpu", "ram", "gpu", "media")):
    """Called on every ask from the iPad: start the readers the shown tiles
    need and return the numbers."""
    global _last_ask
    _last_ask = time.time()
    for w in want:
        for name, fn in READERS.get(w, ()):
            _ensure(name, fn)
    with _lock:
        out = json.loads(json.dumps(data))
        fresh = time.time() - _rt["at"] < RT_FRESH
        if out["gpu"] is not None:             # the NVIDIA driver's GPU temperature (what the NVIDIA app shows) wins
            if out["gpu"].get("temp") is not None:
                out["gpu"]["temp_src"] = "nvidia"
            elif fresh and _rt["gpu"] is not None:
                out["gpu"]["temp"], out["gpu"]["temp_src"] = _rt["gpu"], "rtss"
        elif fresh and _rt["gpu"] is not None:
            out["gpu"] = {"name": "GPU", "load": None, "temp": _rt["gpu"], "temp_src": "rtss"}
        if out["cpu"].get("temp_src") == "rtss" and not fresh:
            out["cpu"]["temp"] = None          # Afterburner closed: don't show a stale number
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
