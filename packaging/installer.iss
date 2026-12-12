; Inno Setup script for the iPad Display desktop app.
; Installs for the signed-in user only (no admin prompt) into
; %LOCALAPPDATA%\Programs\iPad Display. Settings live in
; %LOCALAPPDATA%\iPad Display and are never touched by an update or uninstall.
; The Windows workflow builds it with:  iscc /DAppBuild=N /DAppVersion=1.0.N packaging\installer.iss

#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#ifndef AppBuild
  #define AppBuild "0"
#endif

[Setup]
AppId={{7C1E4C1B-5D0F-4C8E-9B5E-1A2D3C4B5E6F}
AppName=iPad Display
AppVersion={#AppVersion}
AppVerName=iPad Display {#AppVersion}
AppPublisher=iPad Display (personal build)
DefaultDirName={localappdata}\Programs\iPad Display
DefaultGroupName=iPad Display
DisableProgramGroupPage=yes
DisableDirPage=yes
DisableReadyPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=IPadDisplaySetup
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\IPadDisplay.exe
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Setup asks to close a running copy (updates close it themselves first).
AppMutex=iPadDisplayHost
CloseApplications=no

[Tasks]
Name: "autostart"; Description: "Start iPad Display when I sign in to Windows (recommended)"
Name: "desktopicon"; Description: "Put an icon on the desktop"; Flags: unchecked

[InstallDelete]
; Old program files from the previous build (settings are elsewhere).
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\IPadDisplay\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\iPad Display"; Filename: "{app}\IPadDisplay.exe"
Name: "{autodesktop}\iPad Display"; Filename: "{app}\IPadDisplay.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; \
  ValueName: "iPad Display"; ValueData: """{app}\IPadDisplay.exe"" --background"; \
  Tasks: autostart; Flags: uninsdeletevalue

[Run]
; Also runs after a silent update, which is how the app comes back by itself.
Filename: "{app}\IPadDisplay.exe"; Parameters: "--background"; Description: "Start iPad Display now"; \
  Flags: nowait postinstall

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/IM IPadDisplay.exe /F"; Flags: runhidden; RunOnceId: "StopApp"
