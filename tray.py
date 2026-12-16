"""An icon next to the Windows clock while the host runs: shows whether the
iPad is connected, switches profiles, opens the log, and quits.

Needs the optional pystray package (start.bat installs it). Without it the
host runs exactly as before, just without the icon."""
import os
import threading
import time

try:
    import pystray
    from PIL import Image, ImageDraw
except Exception:            # not installed, or not on a desktop
    pystray = None

AVAILABLE = pystray is not None


def _image(connected):
    """A small tablet: blue while the iPad is connected, grey otherwise."""
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    body = (79, 140, 255, 255) if connected else (140, 146, 158, 255)
    d.rounded_rectangle((6, 12, 58, 52), radius=7, fill=body)
    d.rounded_rectangle((11, 17, 53, 47), radius=3, fill=(16, 18, 24, 255))
    if connected:
        d.rectangle((15, 21, 49, 43), fill=(79, 140, 255, 120))
    return img


class Tray:
    def __init__(self, status, deck_ctl, log_path, folder, quit_cb):
        """status() -> (connected: bool, text: str); deck_ctl is the host's
        profile switcher; quit_cb() stops the host."""
        self.status, self.deck, self.log_path, self.folder, self.quit_cb = \
            status, deck_ctl, log_path, folder, quit_cb
        self.icon = None
        self._last = None

    # -- menu
    def _profile_items(self):
        import deck
        data = deck.load()

        def make(name):
            def act(icon, item):
                threading.Thread(target=self._switch, args=(name,), daemon=True).start()

            def checked(item):
                return deck.load().get("active") == name
            return pystray.MenuItem(name, act, checked=checked, radio=True)
        return [make(p["name"]) for p in data["profiles"]]

    def _switch(self, name):
        try:
            self.deck.switch(name)
        except Exception as e:
            print("[tray] couldn't switch profile:", e, flush=True)

    def _menu(self):
        import apppaths
        import desktop
        import hostsettings
        import updater

        def bg(fn):
            return lambda icon, item: threading.Thread(target=fn, daemon=True).start()

        def update_label(item):
            s = updater.snapshot()
            return f"Install update (build {(s.get('latest') or {}).get('build')}) and restart"

        def toggle_auto(icon, item):
            hostsettings.update({"auto_update": not hostsettings.get("auto_update")})
            icon.update_menu()

        def toggle_start(icon, item):
            try:
                desktop.set_autostart(not desktop.autostart_on())
            except Exception as e:
                print("[tray] couldn't change start with Windows:", e, flush=True)
            icon.update_menu()

        def screen_setup():
            res = desktop.screen_setup()
            print(f"[tray] automatic screen setup: {res}", flush=True)
            if res == "ok":
                desktop.message("Done. iPad Display restarts now so it can switch the iPad's screen "
                                "on and off by itself.")
                self.restart()

        def gpu_item(label, choice):
            def act():
                res = desktop.screen_gpu(choice)
                print(f"[tray] iPad screen GPU -> {choice}: {res}", flush=True)
                if res == "ok":
                    desktop.message("Done. iPad Display restarts now so it captures and encodes "
                                    "on that graphics card too.")
                    self.restart()

            def checked(item):
                import gpus
                return (gpus.vdd_gpu_vendor() or "auto") == choice
            return pystray.MenuItem(label, bg(act), checked=checked, radio=True)

        gpu_menu = pystray.Menu(
            gpu_item("Intel GPU (keeps the NVIDIA GPU free)", "intel"),
            gpu_item("NVIDIA GPU", "nvidia"),
            gpu_item("Automatic (driver's choice)", "auto"),
        )

        def enc_item(label, value):
            def act(icon, item):
                hostsettings.update({"video_encoder": value})
                print(f"[tray] video encoder -> {value}", flush=True)
                icon.update_menu()
            return pystray.MenuItem(label, act, radio=True,
                                    checked=lambda item: (hostsettings.get("video_encoder") or "auto") == value)

        enc_menu = pystray.Menu(
            enc_item("Automatic (NVIDIA's video chip, smoothest)", "auto"),
            enc_item("Intel Quick Sync only (NVIDIA card never used)", "qsv"),
        )

        def size_item(label, value):
            def act(icon, item):
                hostsettings.update({"video_size": value})
                print(f"[tray] video while moving -> {value}", flush=True)
                icon.update_menu()
            return pystray.MenuItem(label, act, radio=True,
                                    checked=lambda item: (hostsettings.get("video_size") or "auto") == value)

        size_menu = pystray.Menu(
            size_item("Automatic (full size with the GPU encoder, else half)", "auto"),
            size_item("Smooth (half size while moving, sharp when it stops)", "half"),
            size_item("Sharp (full size, needs a fast PC)", "full"),
        )

        version = (f"Version {apppaths.VERSION} (build {apppaths.BUILD})" if apppaths.FROZEN
                   else "Running from the source folder")
        frozen = apppaths.FROZEN
        more = pystray.Menu(
            pystray.MenuItem(version, None, enabled=False),
            pystray.MenuItem("Check for updates now", lambda icon, item: updater.check_soon(), visible=frozen),
            pystray.MenuItem("Install updates by themselves", toggle_auto, visible=frozen,
                             checked=lambda item: bool(hostsettings.get("auto_update"))),
            pystray.MenuItem("Start with Windows", toggle_start, visible=frozen,
                             checked=lambda item: desktop.autostart_on()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Set up the automatic iPad screen (admin)...", bg(screen_setup), visible=frozen),
            pystray.MenuItem("GPU that draws the iPad's screen (admin)", gpu_menu, visible=frozen),
            pystray.MenuItem("Video encoder", enc_menu),
            pystray.MenuItem("Video while moving", size_menu),
            pystray.MenuItem("Run the self-test", lambda icon, item: desktop.launch_tool("--selftest")),
            pystray.MenuItem("GPU check", lambda icon, item: desktop.launch_tool("--gpu-check")),
        )
        return pystray.Menu(
            pystray.MenuItem(lambda item: self.status()[1], None, enabled=False),
            pystray.MenuItem(update_label, lambda icon, item: self._install_update(),
                             visible=lambda item: updater.snapshot()["status"] == "ready"),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Profile", pystray.Menu(lambda: self._profile_items())),
            pystray.MenuItem("Open log", lambda icon, item: self._open(self.log_path),
                             visible=lambda item: os.path.exists(self.log_path)),
            pystray.MenuItem("Open folder", lambda icon, item: self._open(self.folder)),
            pystray.MenuItem("More", more),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit iPad Display", self._quit),
        )

    def _install_update(self):
        import updater
        try:
            if not updater.install_now():
                s = updater.snapshot()
                print(f"[update] Install update: nothing to install (status {s['status']}, "
                      f"downloaded file: {updater._ready_path})", flush=True)
                import desktop
                desktop.message("The update isn't downloaded yet (or the download went missing). "
                                "Try tray > More > Check for updates now, then again in a minute.")
        except Exception as e:
            import traceback
            print("[update] Install update failed:", e, flush=True)
            traceback.print_exc()
            import desktop
            desktop.message(f"Couldn't start the update: {e}", error=True)

    def restart(self):
        """Start a fresh copy of the app once this one has quit (after setup)."""
        import subprocess
        import sys
        ps = (f"Wait-Process -Id {os.getpid()} -Timeout 30 -ErrorAction SilentlyContinue; "
              f"Start-Process -FilePath '{sys.executable}' -ArgumentList '--background'")
        subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps],
                         creationflags=0x08000000 | 0x00000008, close_fds=True)
        if self.icon:
            self.icon.stop()
        self.quit_cb()

    @staticmethod
    def _open(path):
        try:
            os.startfile(path)
        except Exception as e:
            print("[tray] couldn't open", path, e, flush=True)

    def _quit(self, icon, item):
        icon.stop()
        self.quit_cb()

    # -- life
    def start(self):
        if not AVAILABLE:
            return False
        connected, text = self.status()
        self.icon = pystray.Icon("iPadDisplay", _image(connected), f"iPad Display: {text}", self._menu())
        threading.Thread(target=self.icon.run, name="tray", daemon=True).start()
        threading.Thread(target=self._follow, name="tray-status", daemon=True).start()
        return True

    def _follow(self):
        while True:
            time.sleep(2.0)
            try:
                connected, text = self.status()
                import updater
                up = updater.state["status"]
                if (connected, text, up) != self._last:
                    self._last = (connected, text, up)
                    self.icon.icon = _image(connected)
                    self.icon.title = f"iPad Display: {text}"
                    self.icon.update_menu()
            except Exception:
                pass
