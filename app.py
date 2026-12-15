"""IPadDisplay.exe: the installed desktop app (built by PyInstaller on GitHub).

  IPadDisplay.exe              the host, in the background, with the tray icon
  IPadDisplay.exe --selftest   the self-test, in its own window
  IPadDisplay.exe --gpu-check  the GPU check, in its own window

From the source folder, start.bat and server.py still work as before."""
import os
import sys


def _tool(mod_name):
    import desktop
    animate = "--animate" in sys.argv
    if not animate:
        desktop.attach_console()
    sys.argv = [mod_name + ".py"] + [a for a in sys.argv[1:] if a not in ("--selftest", "--gpu-check")]
    os.chdir(__import__("apppaths").DATA_DIR)
    code = 0
    try:
        __import__(mod_name).main()
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else 0
    except Exception as e:
        print("\nError:", e)
        code = 1
    if not animate:
        print("\nFiles are in", os.getcwd())
        try:
            os.startfile(os.getcwd())
            input("Press Enter to close this window.")
        except Exception:
            pass
    sys.exit(code)


def _import_check():
    """For the build: every module the app may load later is really inside it."""
    import importlib
    import apppaths
    need = ["server", "selftest", "gpucheck", "tray", "vdd", "usb_bridge", "updater", "memtrim", "desktop",
            "av", "soundcard", "pystray", "cryptography", "sympy", "simplejpeg", "tkinter", "comtypes"]
    maybe = ["dxcam"]                       # needs a real screen output (a build machine may have none)
    lines, bad = [], False
    for name in need + maybe:
        try:
            importlib.import_module(name)
            lines.append(f"  {name}: ok")
        except Exception as e:
            lines.append(f"  {name}: {type(e).__name__}: {e}")
            bad = bad or name in need
    with open(apppaths.data("import-check.txt"), "w", encoding="utf-8") as f:
        f.write(("failed" if bad else "ok") + "\n" + "\n".join(lines) + "\n")
    sys.exit(1 if bad else 0)


def main():
    if "--import-check" in sys.argv:
        _import_check()
    if "--mem-profile" in sys.argv:
        import memprofile
        memprofile.main()
        sys.exit(0)
    if "--selftest" in sys.argv:
        _tool("selftest")
    if "--gpu-check" in sys.argv:
        _tool("gpucheck")

    import apppaths
    import desktop
    # A windowed program has nowhere to print to until the log is open.
    if sys.stdout is None or sys.stderr is None:
        sys.stdout = sys.stderr = open(os.devnull, "w")
    if not desktop.single_instance():
        if "--background" not in sys.argv:
            desktop.message("iPad Display is already running. Its icon is next to the clock "
                            "(click the ^ arrow if you don't see it).")
        return
    os.chdir(apppaths.DATA_DIR)
    if "--background" not in sys.argv:
        sys.argv.append("--background")      # the app always logs to host.log and lives in the tray
    import server
    server._log_to_file(apppaths.data("host.log"))
    server.LOG_OPEN = True
    print(f"[app] iPad Display {apppaths.VERSION} (build {apppaths.BUILD}"
          f"{', ' + apppaths.COMMIT[:7] if apppaths.COMMIT else ''})", flush=True)
    desktop.migrate()
    try:
        server.main()
    except SystemExit as e:
        if isinstance(e.code, str):
            print(e.code, flush=True)
            desktop.message(e.code.strip(), error=True)
        raise


if __name__ == "__main__":
    main()
