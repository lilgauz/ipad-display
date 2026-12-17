"""Keeps the desktop app and the iPad app up to date from GitHub.

Every push to main makes GitHub build a new Windows installer (release
"host-latest") and, when the iPad app changed, a new IPadDisplay.ipa
(release "latest"). This module looks at both now and then:

  - Desktop app (only the installed IPadDisplay.exe, not the source folder):
    a newer build is downloaded in the background and checked against its
    SHA-256. It is installed by itself once no iPad is using the host
    (nothing streamed and no buttons used for 2 minutes), or at once from
    the tray or the iPad's settings. The installer replaces the program and
    starts it again; settings live elsewhere and are kept.
  - iPad app: the host only learns the newest build number, so the iPad's
    settings can say an update is waiting and hand it to SideStore, which
    signs and installs it (iOS doesn't let anything else install apps).

Cost: one small HTTPS request when the host starts and every 6 hours, on
its own sleeping thread. Nothing runs while the iPad streams.
"""
import hashlib
import json
import os
import subprocess
import tempfile
import threading
import time
import urllib.request

import apppaths

REPO = "lilgauz/ipad-display"
HOST_MANIFEST = os.environ.get("IPD_UPDATE_MANIFEST") or \
    f"https://github.com/{REPO}/releases/download/host-latest/latest.json"   # (the env var is for the build's update test)
IPA_SOURCE = f"https://github.com/{REPO}/releases/download/latest/sidestore-source.json"
IPA_URL = f"https://github.com/{REPO}/releases/download/latest/IPadDisplay.ipa"
FIRST_CHECK = float(os.environ.get("IPD_UPDATE_FIRST_CHECK") or 90.0)   # seconds after start
EVERY = 6 * 3600.0
IDLE_BEFORE_INSTALL = 120.0
_NO_WINDOW = 0x08000000

state = {
    "frozen": apppaths.FROZEN,
    "build": apppaths.BUILD, "version": apppaths.VERSION, "commit": apppaths.COMMIT,
    "latest": None,           # newest desktop build on GitHub: {"build", "version", "notes", ...}
    "status": "idle",         # idle | checking | downloading | ready | installing | error
    "error": "",
    "checked": 0.0,
    "ipa": None,              # newest iPad app: {"build", "version", "url", "date"}
}
_lock = threading.Lock()
_wake = threading.Event()
_ready_path = None
_busy = lambda: False         # noqa: E731
_restart = None


def _get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "iPadDisplay-updater",
                                               "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _set(**kw):
    with _lock:
        state.update(kw)


def snapshot():
    with _lock:
        s = dict(state)
    latest = s.get("latest") or {}
    s["update_available"] = bool(s["frozen"] and latest.get("build", 0) > s["build"])
    s["ipa_install_link"] = "sidestore://install?url=" + IPA_URL
    s["ipa_source_link"] = "sidestore://source?url=" + IPA_SOURCE
    return s


def check():
    """Look for new builds now. Safe to call from any thread."""
    with _lock:
        if state["status"] in ("idle", "error"):
            state["status"] = "checking"
    err = ""
    try:
        src = json.loads(_get(IPA_SOURCE))
        app = (src.get("apps") or [{}])[0]
        v = (app.get("versions") or [{}])[0]
        _set(ipa={"build": int(v.get("buildVersion") or 0), "version": v.get("version", ""),
                  "url": v.get("downloadURL") or IPA_URL, "date": v.get("date", "")})
    except Exception as e:
        err = f"iPad app: {e}"
    try:
        m = json.loads(_get(HOST_MANIFEST))
        m["build"] = int(m.get("build") or 0)
        _set(latest=m)
    except Exception as e:
        err = (err + "; " if err else "") + f"desktop app: {e}"
    with _lock:
        state.update(checked=time.time(), error=err)
        if state["status"] == "checking":
            state["status"] = "error" if err else "idle"
    if err:
        print(f"[update] couldn't check for updates ({err})", flush=True)
    s = snapshot()
    if s["update_available"] and state["status"] not in ("downloading", "ready", "installing"):
        print(f"[update] desktop app build {s['latest']['build']} is out (this is build {s['build']}): "
              "downloading it.", flush=True)
        _download(s["latest"])
    return snapshot()


def _download(m):
    global _ready_path
    _set(status="downloading")
    try:
        folder = apppaths.data("updates")
        os.makedirs(folder, exist_ok=True)
        for old in os.listdir(folder):              # earlier downloads
            try:
                os.remove(os.path.join(folder, old))
            except OSError:
                pass
        path = os.path.join(folder, f"IPadDisplaySetup-{m['build']}.exe")
        data = _get(m["url"], timeout=300)
        got = hashlib.sha256(data).hexdigest()
        if got.lower() != str(m.get("sha256", "")).lower():
            raise ValueError("the download didn't match its checksum (GitHub may still be uploading it)")
        with open(path, "wb") as f:
            f.write(data)
        _ready_path = path
        _set(status="ready", error="")
        print(f"[update] build {m['build']} is downloaded; it installs once the iPad isn't in use "
              "(or now, from the tray).", flush=True)
    except Exception as e:
        _set(status="error", error=f"download: {e}")
        print(f"[update] couldn't download the update: {e}", flush=True)


def install_now():
    """Run the downloaded installer once this app has closed, then quit.
    Returns False if there's nothing to install."""
    if not (apppaths.FROZEN and _ready_path and os.path.exists(_ready_path) and _restart):
        return False
    _set(status="installing")
    print(f"[update] installing {os.path.basename(_ready_path)} and restarting.", flush=True)
    import sys
    exe = os.path.abspath(sys.executable)
    log = apppaths.data("update-install.log")
    args = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-", f'/LOG="{log}"']
    try:
        import desktop
        if not desktop.autostart_on():
            args.append("/MERGETASKS=!autostart")      # keep "Start with Windows" off if you turned it off
    except Exception:
        pass
    # A small PowerShell script, run once this app has quit:
    #  1. wait for this process to end, then for any other copy of the app
    #     (an open self-test or GPU check window keeps the program's files in
    #     use, and the installer can't replace files in use: it gave up
    #     silently and nothing started again), closing those after 20 s;
    #  2. run the installer and wait for it (its log goes to update-install.log);
    #  3. if it failed, start the old app again instead of leaving nothing running.
    # The installer itself starts the new app when it works.
    def q(x):
        return "'" + str(x).replace("'", "''") + "'"
    steps = apppaths.data("update-steps.log")
    ps = "\r\n".join([
        "$ErrorActionPreference = 'SilentlyContinue'",
        f"$steps = {q(steps)}",
        "function Say($m) { Add-Content -Path $steps -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + '  ' + $m) }",
        f"Say 'update script started; waiting for the app (pid {os.getpid()}) to close'",
        f"Wait-Process -Id {os.getpid()} -Timeout 30",
        f"if (Get-Process -Id {os.getpid()}) {{ Say 'the app did not close in 30 s: ending it'; Stop-Process -Id {os.getpid()} -Force; Start-Sleep 1 }}",
        f"$exe = {q(exe)}",
        "$dir = Split-Path $exe",
        "$t = 0",
        # every program running from the install folder (other copies, ipdenc.exe) keeps files in use
        "while (($others = Get-Process | Where-Object { $_.Path -and $_.Path.StartsWith($dir, [StringComparison]::OrdinalIgnoreCase) }) -and $t -lt 20) { Start-Sleep 1; $t++ }",
        "if ($others) { Say ('still running from the program folder, ending: ' + (($others | ForEach-Object { $_.Name + ' ' + $_.Id }) -join ', ')); $others | Stop-Process -Force; Start-Sleep 1 }",
        "Say 'running the installer'",
        f"$p = Start-Process -FilePath {q(_ready_path)} -ArgumentList {', '.join(q(a) for a in args)} -PassThru",
        "if (-not $p) { Say ('the installer did not start: ' + $Error[0]) }",
        "$null = $p.Handle",           # (Windows PowerShell only fills ExitCode if the handle was taken)
        "if (-not $p.WaitForExit(300000)) { Say 'the installer is still running after 5 minutes: ending it'; $p | Stop-Process -Force }",
        "Say ('installer exit code: ' + $p.ExitCode)",
        f"Add-Content -Path {q(log)} -Value (\"installer exit code: \" + $p.ExitCode)",
        "Start-Sleep 8",
        "if (-not (Get-Process | Where-Object { $_.Path -eq $exe })) { Say 'the app is not running: starting it'; Start-Process -FilePath $exe -ArgumentList '--background' } else { Say 'the app is running again' }",
    ])
    script = os.path.join(os.path.dirname(_ready_path), "install.ps1")
    with open(script, "w", encoding="utf-8-sig") as f:
        f.write(ps)
    # The script must outlive this app. It used to be started DETACHED_PROCESS,
    # where PowerShell has no console at all and quit before its first line,
    # so the app closed and nothing ever ran (the "update and restart does
    # nothing" bug). Now: a hidden console of its own, its own process group,
    # and out of this app's job if it's in one (a job can end its processes
    # together), with PowerShell's own output kept in update-ps.log.
    cmd = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script]
    out = open(apppaths.data("update-ps.log"), "w", encoding="utf-8")
    base = 0x08000000 | 0x00000200          # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    with open(steps, "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S") + f"  starting the update script ({script})\n")
    try:
        subprocess.Popen(cmd, creationflags=base | 0x01000000,   # CREATE_BREAKAWAY_FROM_JOB
                         stdin=subprocess.DEVNULL, stdout=out, stderr=out, cwd=tempfile.gettempdir())
    except OSError:                          # the job doesn't allow leaving it
        subprocess.Popen(cmd, creationflags=base,
                         stdin=subprocess.DEVNULL, stdout=out, stderr=out, cwd=tempfile.gettempdir())
    out.close()
    _restart()
    return True


def last_install_result():
    """The end of the last update's installer log, if the update didn't go in."""
    try:
        with open(apppaths.data("update-install.log"), encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return None
    code = next((ln.split(":")[-1].strip() for ln in reversed(lines) if ln.startswith("installer exit code")), None)
    if code in (None, "0"):
        return None
    errs = [ln for ln in lines if "error" in ln.lower() or "failed" in ln.lower() or "in use" in ln.lower()]
    return f"exit code {code}" + (": " + " | ".join(errs[-3:]) if errs else "")


def check_soon():
    _wake.set()


def start(busy, restart, auto_install=lambda: True):
    """busy() -> True while an iPad uses the host; restart() quits the host
    for the installer (keeping the iPad's screen as it is)."""
    global _busy, _restart
    _busy, _restart = busy, restart
    if apppaths.FROZEN:
        bad = last_install_result()
        if bad:
            print(f"[update] the last update didn't install ({bad}). Details: update-install.log "
                  "in this folder. It will be tried again.", flush=True)

    def loop():
        _wake.wait(FIRST_CHECK)
        quiet_since = time.monotonic()
        next_check = 0.0
        while True:
            _wake.clear()
            if time.monotonic() >= next_check or state["checked"] == 0:
                try:
                    check()
                except Exception as e:
                    print("[update] error:", e, flush=True)
                next_check = time.monotonic() + EVERY
            if _busy():
                quiet_since = time.monotonic()
            elif (state["status"] == "ready" and auto_install()
                  and time.monotonic() - quiet_since >= IDLE_BEFORE_INSTALL):
                if install_now():
                    return
            # wake every minute while an update waits for a quiet moment, else at the next check
            wait = 60.0 if state["status"] == "ready" else max(5.0, next_check - time.monotonic())
            if _wake.wait(wait):
                next_check = 0.0                      # "check now" from the tray or the iPad
    threading.Thread(target=loop, daemon=True, name="updater").start()
