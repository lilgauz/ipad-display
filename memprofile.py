"""IPadDisplay.exe --mem-profile: how much memory each part of the host costs.

Loads the pieces one at a time and writes what each added (working set =
Task Manager's "Memory", private = memory only this program holds) to
mem-profile.txt in the settings folder. Used by the Windows build on GitHub,
and handy on a real PC to see where memory goes."""
import sys
import time

import apppaths
import memtrim


def main():
    rows = []
    last = memtrim.usage()
    rows.append(("start (Python + the app)", last, (0.0, 0.0)))

    def stage(name, fn):
        nonlocal last
        t = time.perf_counter()
        try:
            fn()
            note = ""
        except Exception as e:
            note = f"  ({type(e).__name__}: {e})"
        now = memtrim.usage()
        rows.append((name + note + f"  [{(time.perf_counter() - t) * 1000:.0f} ms]", now,
                     (now[0] - last[0], now[1] - last[1])))
        last = now

    keep = {}
    stage("numpy", lambda: __import__("numpy"))
    stage("Pillow", lambda: __import__("PIL.Image"))
    stage("aiohttp", lambda: __import__("aiohttp.web"))
    stage("mss + simplejpeg", lambda: (__import__("mss"), __import__("simplejpeg")))
    stage("server (all host modules, nothing started)", lambda: __import__("server"))
    stage("cryptography (Wi-Fi certificate)", lambda: __import__("tlsutil").context())
    stage("pystray (tray icon)", lambda: __import__("pystray"))

    def dx():
        import dxcam
        keep["dx"] = dxcam
    stage("dxcam import (D3D devices on every GPU)", dx)

    def dx_grab():
        cam = keep["dx"].create(output_idx=0, output_color="BGRA", processor_backend="numpy")
        keep["cam"] = cam
        for _ in range(3):
            cam.grab()
            time.sleep(0.05)
    stage("dxcam camera + 3 grabs (screen 0)", dx_grab)

    def cuda():
        import video
        keep["cuda"] = video.warm()
    stage("NVIDIA CUDA start (video.warm)", cuda)
    stage("PyAV import (FFmpeg)", lambda: __import__("av"))

    def enc():
        import numpy as np
        import video
        e = video.Encoder(2360, 1640, verbose=False)
        f = np.zeros((1640, 2360, 4), np.uint8)
        for i in range(3):
            f[:, :, i % 3] = 40 * i
            e.encode(f, key=(i == 0))
        keep["enc"] = e
    stage("H.264 encoder open + 3 frames (2360x1640)", enc)
    stage("encoder closed", lambda: keep.pop("enc").close())
    stage("soundcard import", lambda: __import__("soundcard"))
    stage("sympy import (math pad)", lambda: __import__("sympy"))
    stage("trim (what an idle host gives back)", memtrim.trim)

    lines = [f"{'stage':<62} {'adds MB':>9} {'private+':>9} {'total MB':>9} {'private':>8}"]
    for name, (ws, pv), (dws, dpv) in rows:
        lines.append(f"{name[:62]:<62} {dws:9.0f} {dpv:9.0f} {ws:9.0f} {pv:8.0f}")
    text = "\n".join(lines)
    print(text)
    with open(apppaths.data("mem-profile.txt"), "w", encoding="utf-8") as f:
        f.write(f"iPad Display {apppaths.VERSION} build {apppaths.BUILD}, Python {sys.version.split()[0]}, "
                f"{time.strftime('%Y-%m-%d %H:%M')}\n{text}\n")


if __name__ == "__main__":
    main()
