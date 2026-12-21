"""PC sound -> iPad: records what the laptop is playing (WASAPI loopback,
via the optional 'soundcard' package) and streams it as 16-bit PCM over a
WebSocket at /audio. 48 kHz stereo is about 1.5 Mbit/s, tiny for the cable."""
import asyncio
import sys
import threading
import warnings

# A short gap in the PC's sound (e.g. nothing playing) is normal; don't fill the log with it.
warnings.filterwarnings("ignore", message="data discontinuity")

RATE = 48000
CHANNELS = 2
BLOCK = 480                   # 10 ms per packet

import importlib.util

import numpy as np

# soundcard is loaded when the iPad first asks for sound, not at start-up.
AVAILABLE = sys.platform == "win32" and importlib.util.find_spec("soundcard") is not None


_said = None                  # the last "[sound] stopped" reason printed


def _load():
    """The soundcard module, with COM ready on this thread. The import comes first:
    soundcard starts COM itself while loading, and takes "already started on this
    thread" (S_FALSE) for an error, so starting COM before it made every load fail."""
    import soundcard as sc
    try:
        import ctypes
        ctypes.windll.ole32.CoInitializeEx(None, 0)       # COM, multithreaded (soundcard only did its first thread)
    except Exception:
        pass
    return sc


def _record(loop, queue, stop):
    """Runs on its own thread: loopback-record the default speakers."""
    global _said
    try:
        sc = _load()
        speaker = sc.default_speaker()
        mic = sc.get_microphone(id=str(speaker.name), include_loopback=True)
        with mic.recorder(samplerate=RATE, channels=CHANNELS, blocksize=BLOCK) as rec:
            _said = None
            print(f"[sound] sending '{speaker.name}' to the iPad", flush=True)
            while not stop.is_set():
                data = rec.record(numframes=BLOCK)          # float32, frames x channels
                if not data.any():
                    continue                                # silence: send nothing
                pcm = (np.clip(data, -1.0, 1.0) * 32767).astype("<i2").tobytes()
                loop.call_soon_threadsafe(_put, queue, pcm)
    except Exception as e:
        if str(e) != _said:           # (the iPad asks again every 2 s: say it once)
            _said = str(e)
            print("[sound] stopped:", e, flush=True)
    finally:
        loop.call_soon_threadsafe(_put, queue, None)


def _put(queue, item):
    if queue.full():              # the iPad fell behind: drop the oldest
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
    queue.put_nowait(item)


async def stream(ws):
    """Send PC sound to one connected iPad until it disconnects."""
    loop = asyncio.get_running_loop()
    queue = asyncio.Queue(maxsize=20)           # at most 200 ms waiting
    stop = threading.Event()
    threading.Thread(target=_record, args=(loop, queue, stop), daemon=True,
                     name="pc-sound").start()
    try:
        while not ws.closed:
            pcm = await queue.get()
            if pcm is None:
                break
            await ws.send_bytes(pcm)
    finally:
        stop.set()
