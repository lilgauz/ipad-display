"""H.264 video for moving content (scrolling, dragging, video), using the
graphics card's encoder when there is one (NVIDIA NVENC, AMD AMF, Intel QSV)
and x264 otherwise. Needs the optional 'av' package (PyAV).

The stream is low-latency: no B-frames, no lookahead, one packet out per
frame in. It is sent in AVC format (length-prefixed NAL units) together with
an avcC "description", which is what WebCodecs' VideoDecoder expects."""
from fractions import Fraction

import importlib.util
import os

import h264sps

import numpy as np

# PyAV (FFmpeg, ~100 MB of DLLs) is loaded the first time an encoder opens,
# not when the host starts: an idle host waiting for the iPad doesn't need it.
AVAILABLE = importlib.util.find_spec("av") is not None


class _LazyAV:
    def __getattr__(self, name):
        global av
        import av as real  # type: ignore
        av = real
        return getattr(real, name)


av = _LazyAV()

# (encoder, input pixel format, options), fastest first.
_NVENC = {"preset": "p1", "tune": "ull", "zerolatency": "1", "delay": "0",
          "rc": "vbr", "cq": "21", "bf": "0", "forced-idr": "1"}
_QSV = {"preset": "veryfast", "async_depth": "1", "forced_idr": "1", "bf": "0",
        "look_ahead": "0", "low_delay_brc": "1", "scenario": "displayremoting"}
CANDIDATES = [
    # NVENC takes the captured BGRA pixels as they are, so the frame is handed
    # over without any copy or colour conversion on the CPU. Two frame buffers
    # are enough with no delay and no B-frames (the default keeps four or more,
    # ~15 MB of video memory each at 2360x1640); if a driver refuses, the next
    # line opens it with its defaults.
    ("h264_nvenc", "bgra", dict(_NVENC, surfaces="2")),
    ("h264_nvenc", "bgra", _NVENC),
    ("h264_nvenc", "bgr0", _NVENC),
    ("h264_amf", "bgr0", {"usage": "ultralowlatency", "quality": "speed", "rc": "cqp",
                           "qp_i": "20", "qp_p": "22", "bf": "0"}),
    # Intel Quick Sync: takes NV12 only, so the frame is converted on the CPU
    # first (~3-5 ms at 2360x1640, on a few threads). Low-power mode is the
    # fixed-function encoder (the only one on some recent Intel chips) and the
    # "display remoting" scenario is Intel's own setting for streaming a screen.
    # If a driver refuses an option, the next line tries with fewer.
    ("h264_qsv", "nv12", dict(_QSV, low_power="1", global_quality="20")),
    ("h264_qsv", "nv12", dict(_QSV, global_quality="20")),
    ("h264_qsv", "nv12", _QSV),
    ("libx264", "yuv420p", {"preset": "ultrafast", "tune": "zerolatency", "crf": "21",
                            "bf": "0", "rc-lookahead": "0"}),
]


# The card that draws the screen being streamed ("intel", "nvidia", "amd" or
# None): its own encoder is the next choice after NVENC (or the only GPU one
# with the "qsv" setting, which leaves the NVIDIA card alone entirely).
# Set by the host when it finds the screen. See choice() and order().
PREFER = None
_FAMILY = {"intel": "h264_qsv", "nvidia": "h264_nvenc", "amd": "h264_amf", "cpu": "libx264",
           "qsv": "h264_qsv", "nvenc": "h264_nvenc", "amf": "h264_amf", "x264": "libx264"}


def choice():
    """The encoder setting: "auto" (NVIDIA NVENC when there is one, else the
    screen's own card), "qsv" (Intel Quick Sync only, the NVIDIA card is never
    used) or "nvenc". Tray > More > Video encoder; IPD_ENCODER overrides."""
    import os
    env = (os.environ.get("IPD_ENCODER") or "").lower()
    if env:
        return env
    try:
        import hostsettings
        return str(hostsettings.get("video_encoder") or "auto").lower()
    except Exception:
        return "auto"


def scale_setting():
    """'auto' (default): full size on the GPU path (NativeEncoder, fast enough),
    half size on the others. 'half': moving content is encoded at half width and height,
    a quarter of the pixels, so capture-to-iPad keeps up at 60 fps; the iPad
    stretches it to full size and the host re-sends the touched area sharp
    once it stops moving. 'full': encode every pixel (sharper while moving,
    ~4x the encoder work). Tray > More > Video while moving."""
    import os
    env = (os.environ.get("IPD_VIDEO_SIZE") or "").lower()
    if env:
        return env
    try:
        import hostsettings
        return str(hostsettings.get("video_size") or "auto").lower()
    except Exception:
        return "auto"


def order(prefer=None, pick=None):
    """The encoders to try, in order.

    NVENC goes first in "auto" even when Intel draws the screen: it takes the
    captured BGRA as it is (~6 ms a frame), while Quick Sync needs a CPU
    conversion to NV12 first (~23 ms a frame together on a busy laptop, too
    slow for 60 fps). NVENC is its own chip on the card, separate from the
    part that runs games."""
    pick = choice() if pick is None else pick
    first = [_FAMILY[pick]] if pick in _FAMILY else ["h264_nvenc", _FAMILY.get(prefer or "", "")]
    out = []
    for fam in first:
        out += [c for c in CANDIDATES if c[0] == fam and c not in out]
    return out + [c for c in CANDIDATES if c not in out]


def warm():
    """Load the NVIDIA driver's CUDA and NVENC libraries and start CUDA, ahead
    of the first encoder. Opening an encoder holds Python's lock (PyAV calls
    the open without releasing it), so the whole host, picture included, waits
    for it; done here through ctypes, which lets go of the lock, the slowest
    part (loading the driver) no longer happens inside that wait. Uses no video
    memory: no GPU context is made. Safe to call anywhere; does nothing
    without an NVIDIA driver."""
    import ctypes
    import sys
    try:
        if sys.platform == "win32":
            cuda = ctypes.WinDLL("nvcuda.dll")
            ctypes.WinDLL("nvEncodeAPI64.dll")
        else:
            cuda = ctypes.CDLL("libcuda.so.1")
            ctypes.CDLL("libnvidia-encode.so.1")
        return cuda.cuInit(0) == 0
    except Exception:
        return False


def _nals(annexb):
    """Split an Annex B byte stream into NAL units (without start codes)."""
    out, i, n = [], 0, len(annexb)
    starts = []
    while True:
        j = annexb.find(b"\x00\x00\x01", i)
        if j < 0:
            break
        starts.append(j + 3)
        i = j + 3
    for k, s in enumerate(starts):
        e = starts[k + 1] - 3 if k + 1 < len(starts) else n
        nal = annexb[s:e]
        while nal.endswith(b"\x00") and k + 1 < len(starts):   # 4-byte start code's leading zero
            nal = nal[:-1]
        if nal:
            out.append(nal)
    return out


_OPEN = [0]          # encoders open in this process (each holds its own GPU memory)


def open_count():
    return _OPEN[0]


class Encoder:
    def __init__(self, width, height, fps=60, verbose=True, prefer=None, pick=None, only=False):
        if not AVAILABLE:
            raise RuntimeError("PyAV (the 'av' package) is not installed")
        self.w, self.h = width, height                 # the captured screen
        self.size = scale_setting()
        if self.size in ("half", "auto") and width >= 1600:
            self.ow, self.oh = (width // 2) & ~1, (height // 2) & ~1
        else:
            self.ow, self.oh = width & ~1, height & ~1  # what goes into the encoder
        self.scaled = (self.ow, self.oh) != (width, height)
        self.pts = 0
        self.config = None          # (codec string, avcC bytes) once known
        self.ctx = None
        self.prefer = PREFER if prefer is None else prefer
        self.choice = choice() if pick is None else pick
        errors = []
        cands = order(self.prefer, self.choice)
        if only:                               # the self-test times one encoder at a time
            cands = [c for c in cands if c[0] == _FAMILY.get(self.choice)]
        for name, pix, opts in cands:
            if self.scaled and pix in ("bgra", "bgr0"):
                pix = "nv12"     # shrinking needs one CPU pass anyway: make it the NV12 conversion too
            try:
                ctx = av.CodecContext.create(name, "w")
                ctx.width, ctx.height = self.ow, self.oh
                ctx.pix_fmt = pix
                ctx.time_base = Fraction(1, fps)
                ctx.framerate = Fraction(fps, 1)
                # key frames only when asked (Quick Sync keeps this in 16 bits)
                ctx.gop_size = 30000 if name == "h264_qsv" else 100000
                ctx.max_b_frames = 0
                ctx.bit_rate = 40_000_000
                ctx.options = dict(opts)
                ctx.open()
                self.ctx, self.name, self.pix = ctx, name, pix
                # Prove it works (a GPU encoder can open but fail on the first frame).
                self.encode(np.zeros((height, width, 4), np.uint8), key=True)
                break
            except Exception as e:
                errors.append(f"{name}: {e}")
                self.ctx = None
        if self.ctx is None:
            raise RuntimeError("no H.264 encoder works: " + "; ".join(errors))
        _OPEN[0] += 1
        self._counted = True
        if verbose:
            gpu = {"h264_nvenc": "NVIDIA GPU", "h264_amf": "AMD GPU",
                   "h264_qsv": "Intel GPU", "libx264": "CPU"}[self.name]
            print(f"[video] H.264 encoding on the {gpu} ({self.name}) at {self.ow}x{self.oh}"
                  + (f" (moving content at half size of {width}x{height}; sharp again once it stops)"
                     if self.scaled else ""), flush=True)

    def encode(self, bgra, key=False):
        """bgra: HxWx4 uint8 (rows may be padded, as GPU capture gives them).
        Returns (avc bytes, is_key) or (None, False)."""
        frame = _wrap(bgra) if self.pix in ("bgra", "nv12", "yuv420p") else None
        if frame is None:
            bgra = np.ascontiguousarray(bgra)
            if self.pix == "bgr0" and _has_bgr0():
                frame = av.VideoFrame.from_ndarray(bgra, format="bgr0")
            else:
                frame = av.VideoFrame.from_ndarray(bgra, format="bgra")
        if self.scaled:
            frame = _convert(frame, self.pix, self.ow, self.oh)
        elif self.pix not in ("bgra", "bgr0"):
            frame = _convert(frame, self.pix)
        frame.pts = self.pts
        self.pts += 1
        if key:
            frame.pict_type = av.video.frame.PictureType.I
        data = b"".join(bytes(p) for p in self.ctx.encode(frame))
        if not data:
            return None, False
        return _to_avc(self, data)

    def close(self):
        if getattr(self, "_counted", False):
            self._counted = False
            _OPEN[0] -= 1
        try:
            self.ctx.close()
        except Exception:
            pass


def _to_avc(enc, data):
    """Annex B -> (AVC body, is_key); keeps enc.config (codec, avcC) up to date."""
    nals = _nals(data)
    is_key = any((n[0] & 0x1F) == 5 for n in nals)
    sps = next((n for n in nals if (n[0] & 0x1F) == 7), None)
    pps = next((n for n in nals if (n[0] & 0x1F) == 8), None)
    if sps and pps:
        sps = h264sps.low_delay(sps)       # show each frame at once (see h264sps.py)
        avcc = (bytes([1, sps[1], sps[2], sps[3], 0xFF, 0xE1]) + len(sps).to_bytes(2, "big") + sps
                + b"\x01" + len(pps).to_bytes(2, "big") + pps)
        enc.config = (f"avc1.{sps[1]:02x}{sps[2]:02x}{sps[3]:02x}", avcc)
    body = b"".join(len(n).to_bytes(4, "big") + n for n in nals
                    if (n[0] & 0x1F) not in (7, 8, 9))       # SPS/PPS go in avcC; drop AUDs
    return body, is_key


# ------------------------------------------------------------------ native GPU encoder
PIPELINE_STALE = 0.1                   # s: an owed frame older than this is dropped


def native_exe():
    """native/ipdenc.exe (built by CI, shipped next to the app), or None."""
    import os
    import sys
    if sys.platform != "win32" or os.environ.get("IPD_NATIVE") == "0":
        return None
    try:
        import apppaths
        cands = [apppaths.app("ipdenc.exe"), apppaths.app(os.path.join("native", "ipdenc.exe"))]
    except Exception:
        here = os.path.dirname(os.path.abspath(__file__))
        cands = [os.path.join(here, "ipdenc.exe"), os.path.join(here, "native", "ipdenc.exe")]
    return next((p for p in cands if os.path.exists(p)), None)


_NATIVE_BAD = {}         # screen rect -> why the helper failed there (don't retry every motion)


class NativeEncoder:
    """The same interface as Encoder, but the frames never come through Python:
    ipdenc.exe captures the screen itself, converts and shrinks it on the GPU
    and encodes it with that GPU's hardware encoder (see native/ipdenc.cpp).
    encode() ignores the array it's given and asks the helper for the newest
    frame, which is the one the caller just saw change."""

    def __init__(self, width, height, mon, fps=60, verbose=True):
        import json
        import queue
        import subprocess
        import threading
        exe = native_exe()
        if not exe:
            raise RuntimeError("ipdenc.exe isn't there")
        key = (mon["left"], mon["top"], mon["width"], mon["height"])
        if key in _NATIVE_BAD:
            raise RuntimeError(_NATIVE_BAD[key])
        self.w, self.h = width, height
        self.size = scale_setting()
        if self.size == "half" and width >= 1600:          # "auto": full size, the GPU does it easily
            self.ow, self.oh = (width // 2) & ~1, (height // 2) & ~1
        else:
            self.ow, self.oh = width & ~1, height & ~1
        self.scaled = (self.ow, self.oh) != (width, height)
        self.prefer, self.choice = PREFER, choice()
        self.config, self.ctx = None, None
        self.pix = "gpu"
        self._q = queue.Queue()
        self._err = []
        self._ahead = None                    # when the request still owed was sent
        self._last_call, self._wait, self._gap, self._n_ahead, self._cpu = 0.0, None, None, 0, 0.0
        self._tiles, self.pre = False, None
        self.sync_ms = None
        self.pipeline = os.environ.get("IPD_PIPELINE", "1") != "0"
        args = [exe, "--left", str(mon["left"]), "--top", str(mon["top"]),
                "--width", str(mon["width"]), "--height", str(mon["height"]),
                "--out-width", str(self.ow), "--out-height", str(self.oh),
                "--fps", str(fps), "--bitrate", "20000000"]
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     creationflags=0x08000000)      # CREATE_NO_WINDOW
        threading.Thread(target=self._read, daemon=True, name="ipdenc-out").start()
        threading.Thread(target=self._read_err, daemon=True, name="ipdenc-err").start()
        try:
            flags, data = self._get(8.0)
            if not flags & 0x80:
                raise RuntimeError("no hello from ipdenc")
            self.info = json.loads(data.decode("utf-8", "replace"))
            self.name = "gpu:" + (self.info.get("encoder") or "Media Foundation")
            body, is_key = self.encode(None, key=True)
            if not self.config:
                raise RuntimeError("the first key frame had no SPS/PPS")
        except Exception as e:
            self.close()
            why = f"{e}; {' / '.join(self._err[-3:])}".strip("; /")
            _NATIVE_BAD[key] = why
            raise RuntimeError(why)
        _OPEN[0] += 1
        self._counted = True
        if verbose:
            print(f"[video] H.264 on the GPU without copies: {self.info.get('adapter')} capturing, "
                  f"{self.info.get('encoder')} encoding at {self.ow}x{self.oh}"
                  + (f" (half size of {width}x{height} while moving)" if self.scaled else ""), flush=True)

    def _read(self):
        import struct
        out = self.proc.stdout
        try:
            while True:
                head = out.read(5)
                if len(head) < 5:
                    break
                n, flags = struct.unpack("<IB", head)
                data = out.read(n) if n else b""
                self._q.put((flags, data))
        finally:
            self._q.put(None)

    def _read_err(self):
        for line in self.proc.stderr:
            text = line.decode("utf-8", "replace").strip()
            if text:
                self._err.append(text)
                if "ready" not in text:
                    print(f"[video] {text}", flush=True)

    def _get(self, timeout):
        import queue
        try:
            item = self._q.get(timeout=timeout)
        except queue.Empty:
            raise RuntimeError(f"ipdenc didn't answer in {timeout:.1f} s")
        if item is None:
            raise RuntimeError(f"ipdenc stopped (exit {self.proc.poll()})")
        return item

    def encode(self, bgra, key=False):
        """Asks for the newest frame and returns it. Only when getting a frame
        back takes most of the time between frames does one request stay ahead
        in the helper, so it encodes the next frame while this one goes out
        (one frame of delay for up to twice the frames); that is re-checked
        every 60 frames. A key frame, or a request
        left over from more than PIPELINE_STALE s ago, is answered directly."""
        import time
        now = time.perf_counter()
        self.pre = None
        if self._ahead is not None and (key or self._tiles or now - self._ahead > PIPELINE_STALE
                                        or self._n_ahead >= 60):
            # The frame still owed is older than what the iPad should show now
            # (picture tiles went out since, a pause, a key frame wanted), or
            # it's time to check the head start is still needed. It can't be
            # thrown away, since later frames build on it: it goes along to be
            # decoded but not shown, and this call's frame is answered directly.
            flags, data = self._get(2.0)
            if data:
                self.pre = _to_avc(self, data)[0]
            self._ahead, self._n_ahead, self._wait = None, 0, None
        self._tiles = False
        self.proc.stdin.write(b"K" if key else b"F")
        self.proc.stdin.flush()
        if self._ahead is None:
            busy = time.thread_time() - self._cpu if self._cpu else 0.0   # the host's own work since last time
            flags, data = self._get(2.0)
            took = time.perf_counter() - now
            self.sync_ms = took * 1000        # how long a frame takes, asked and answered
            gap = min(now - self._last_call, 0.2) if self._last_call else 0.2
            # Run ahead only when waiting for each frame leaves no slack: the
            # wait plus the host's own work fill the time between frames, so
            # frames would be missed. Otherwise the newest frame goes out at
            # once, with no extra delay.
            chain = took + busy
            self._wait = chain if self._wait is None else self._wait * 0.7 + chain * 0.3
            self._gap = gap if self._gap is None else self._gap * 0.7 + gap * 0.3
            if self.pipeline and not key and self._wait > 0.85 * self._gap:
                self.proc.stdin.write(b"F")   # start the next one now
                self.proc.stdin.flush()
                self._ahead = time.perf_counter()
        else:
            flags, data = self._get(2.0)      # the one asked for last time
            self._ahead = now                 # this call's request is now the one ahead
            self._n_ahead += 1
        self._last_call = now
        self._cpu = time.thread_time()
        if not data:
            body, self.pre = self.pre, None
            return body, False
        return _to_avc(self, data)

    def tiles_sent(self):
        """Picture tiles went to the iPad: a frame still owed is now older than them."""
        self._tiles = True

    def close(self):
        if getattr(self, "_counted", False):
            self._counted = False
            _OPEN[0] -= 1
        p = getattr(self, "proc", None)
        if p is None:
            return
        if p.poll() is not None:
            for f in (p.stdin, p.stdout, p.stderr):
                try:
                    f.close()
                except Exception:
                    pass
            return
        try:
            p.stdin.write(b"Q")
            p.stdin.flush()
            p.wait(timeout=1.0)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass
        for f in (p.stdin, p.stdout, p.stderr):
            try:
                f.close()
            except Exception:
                pass


def native_first():
    """True when moving content goes to ipdenc.exe (its own process), so this
    one never opens FFmpeg's encoder or NVIDIA's CUDA unless ipdenc fails."""
    pick = choice()
    own = {"intel": "qsv", "nvidia": "nvenc", "amd": "amf"}.get(PREFER or "")
    return bool(native_exe()) and (pick == "auto" or pick == own)


def open_encoder(width, height, mon=None, verbose=True):
    """The fastest encoder that works: the native GPU one when the setting
    allows it (auto, or the screen card's own family), else Encoder."""
    if mon is not None and native_first():
        try:
            return NativeEncoder(width, height, mon, verbose=verbose)
        except Exception as e:
            if verbose:
                print(f"[video] GPU encoder without copies isn't available here ({e}); "
                      "using the usual one.", flush=True)
    return Encoder(width, height, verbose=verbose)


_THREADS = [None]


def _convert(frame, pix, w=None, h=None):
    """BGRA -> NV12 / YUV420 (and shrunk to w x h if given), split over a few
    CPU threads. At 2360x1640: ~5 ms on one thread, ~3 ms on four; shrinking
    to half size in the same pass: ~2 ms on four."""
    if _THREADS[0] is None:
        import os
        _THREADS[0] = max(1, min(8, (os.cpu_count() or 2) // 3))
    kw = {"format": pix}
    if w:
        kw.update(width=w, height=h, interpolation="AREA")
    if _THREADS[0] > 1:
        try:
            return frame.reformat(threads=_THREADS[0], **kw)
        except TypeError:                 # PyAV older than 14: no threads argument
            _THREADS[0] = 1
    return frame.reformat(**kw)


def _wrap(bgra):
    """A frame that uses the array's memory directly (no copy), if PyAV can."""
    try:
        return av.VideoFrame.from_numpy_buffer(bgra, format="bgra")
    except Exception:
        return None


_BGR0 = None


def _has_bgr0():
    global _BGR0
    if _BGR0 is None:
        try:
            av.VideoFrame.from_ndarray(np.zeros((2, 2, 4), np.uint8), format="bgr0")
            _BGR0 = True
        except Exception:
            _BGR0 = False
    return _BGR0
