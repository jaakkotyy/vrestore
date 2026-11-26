; Inno Setup script: the Windows installer, dist\vrestore-setup.exe.
; build_windows.py runs it after PyInstaller, with:
;   ISCC.exe /DAppVersion=<version> /DSourceDir=<PyInstaller's vrestore folder> /O<dist> vrestore.iss
; It installs for the current user only (no administrator prompt) into
; %LOCALAPPDATA%\Programs\vrestore, adds a Start menu entry (and a desktop icon if
; ticked), and can be removed in Settings > Apps. Presets in %LOCALAPPDATA%\vrestore
; are left alone on uninstall.

#ifndef AppVersion
  #error Pass /DAppVersion=<version>
#endif
#ifndef SourceDir
  #error Pass /DSourceDir=<folder with vrestore.exe>
#endif

[Setup]
; The AppId identifies vrestore to Windows: keep it, so a newer installer upgrades the old one.
AppId={{054299D0-971F-40E7-A122-4D847E38C3D9}
AppName=vrestore
AppVersion={#AppVersion}
AppVerName=vrestore {#AppVersion}
AppPublisher=jaakkotyy
AppPublisherURL=https://github.com/jaakkotyy/vrestore
AppSupportURL=https://github.com/jaakkotyy/vrestore/issues
AppUpdatesURL=https://github.com/jaakkotyy/vrestore/releases/latest
PrivilegesRequired=lowest
DefaultDirName={autopf}\vrestore
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
DefaultGroupName=vrestore
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
WizardStyle=modern
OutputBaseFilename=vrestore-setup
Compression=lzma2/max
SolidCompression=yes
LZMANumBlockThreads=4
UninstallDisplayIcon={app}\vrestore.exe
UninstallDisplayName=vrestore
CloseApplications=yes
SetupLogging=yes

[Tasks]
Name: "desktopicon"; Description: "Put a vrestore icon on the desktop"; GroupDescription: "Shortcuts:"

[InstallDelete]
; An upgrade replaces the libraries completely, so no files of an older version stay behind.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\vrestore"; Filename: "{app}\vrestore.exe"; Comment: "Restore old home videos"
Name: "{group}\Read me"; Filename: "{app}\READ ME FIRST.txt"
Name: "{autodesktop}\vrestore"; Filename: "{app}\vrestore.exe"; Comment: "Restore old home videos"; Tasks: desktopicon

[Run]
Filename: "{app}\vrestore.exe"; Description: "Open vrestore now"; Flags: nowait postinstall skipifsilent
