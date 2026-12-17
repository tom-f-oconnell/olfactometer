; Inno Setup script for the Windows installer (built by .github/workflows/gui.yml, from
; the PyInstaller output in dist\Olfactometer). Installs for the current user only, so
; no administrator rights are needed.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{5C1D9E3A-7B0F-4E61-9A4D-2F3B8C6E0A17}
AppName=Olfactometer
AppVersion={#AppVersion}
AppPublisher=ejhonglab
DefaultDirName={localappdata}\Programs\Olfactometer
DefaultGroupName=Olfactometer
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\..\dist
OutputBaseFilename=Olfactometer-Setup
SetupIconFile=..\..\olfactometer\gui_assets\icon.ico
UninstallDisplayIcon={app}\Olfactometer.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Create a desktop icon"; GroupDescription: "Shortcuts:"

[Files]
Source: "..\..\dist\Olfactometer\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; Old versions' files (e.g. firmware for an older version)
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{group}\Olfactometer"; Filename: "{app}\Olfactometer.exe"
Name: "{userdesktop}\Olfactometer"; Filename: "{app}\Olfactometer.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Olfactometer.exe"; Description: "Open Olfactometer now"; Flags: nowait postinstall skipifsilent
; Reopens it after an update from within it (which runs this silently)
Filename: "{app}\Olfactometer.exe"; Flags: nowait; Check: WizardSilent
