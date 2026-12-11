# The desktop app (installs once, updates itself)

Instead of a folder of Python files and `start.bat`, the host is now a normal
Windows app. GitHub builds it on every push to `main`.

## Install it (once)

1. Download **IPadDisplaySetup.exe** from
   https://github.com/lilgauz/ipad-display/releases/download/host-latest/IPadDisplaySetup.exe
2. Run it. Windows SmartScreen may say "Windows protected your PC" because the
   app isn't code-signed: click **More info > Run anyway**. No admin prompt:
   it installs only for your account, in `%LOCALAPPDATA%\Programs\iPad Display`.
3. Leave **Start iPad Display when I sign in** ticked. The app starts right away
   and lives in the tray (the tablet icon next to the clock).

The first time it runs it moves your settings over from the old `start.bat`
folder (profiles, buttons, PIN, the Wi-Fi certificate the iPad trusts, pinned
apps, snippets, callouts...), stops the old background host and removes the old
auto-start shortcut. After that you can delete the old folder. Recordings stay
where they were.

Settings now live in `%LOCALAPPDATA%\iPad Display` (tray > Open folder), with
`host.log`. Updates and uninstalling never touch that folder.

The automatic screen switch (`display-setup.bat`) keeps working if you ran it
before. On a new PC: tray > More > **Set up the automatic iPad screen (admin)**.

## Updates

- **PC app:** it checks GitHub 90 seconds after starting and every 6 hours.
  A new build downloads in the background (and is checked against its SHA-256),
  then installs itself once the iPad hasn't been used for 2 minutes. The app
  closes, the installer runs silently and starts it again a few seconds later.
  The iPad's virtual screen is left on through the update, so windows on it
  don't jump. To install right away: tray > **Install update**, or on the iPad,
  Settings > About > **Install now**. To stop automatic installs: untick tray >
  More > **Install updates by themselves**.
- **iPad app:** iOS only lets a signing app install apps, so updates go through
  **SideStore**. Once: on the iPad, Settings > About > **Add to SideStore** (or
  in SideStore, Sources > + and paste
  `https://github.com/lilgauz/ipad-display/releases/download/latest/sidestore-source.json`).
  From then on SideStore lists every new build under Updates, and the iPad
  Display app says when one is out, with an **Update with SideStore** button.
  With a free Apple ID, SideStore still has to refresh the app every 7 days;
  it does that in the background when it can, or open SideStore and tap
  Refresh All.

## Memory and speed

- The app is the same code frozen with PyInstaller (one folder, no unpacking
  at start), so streaming is exactly as fast as before.
- Until an iPad shows up (plugged in, or its page opens), the host doesn't load
  GPU capture (dxcam, which also wakes the NVIDIA card), the H.264 encoder
  (FFmpeg) or PC sound, and doesn't start CUDA.
- After a minute with nothing streamed, it hands unused memory back to Windows.
  `host.log` shows a `[memory] idle:` line each time.

## Self-test and GPU check

Tray > More > **Run the self-test** / **GPU check**. Each opens its own window
and saves its report in the settings folder.

## Building it yourself

`.github/workflows/build-windows-app.yml` does it: PyInstaller with
`packaging/ipad-display.spec`, then Inno Setup with `packaging/installer.iss`.
`start.bat` still runs the host from the source folder for development.
