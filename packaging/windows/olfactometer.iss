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
; Windows 7 SP1 or newer (the app is built with 32-bit Python 3.8, the last to support 7)
MinVersion=6.1sp1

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

[UninstallDelete]
; Links to olf-cli.exe for each command (see olfactometer/cli_tools.py)
Type: files; Name: "{app}\olf*.exe"

[Run]
; (re)makes those links, and offers to use them instead of another install's commands
Filename: "{app}\Olfactometer.exe"; Parameters: "--cli-tools links"; Flags: waituntilterminated; Check: WizardSilent
Filename: "{app}\Olfactometer.exe"; Parameters: "--cli-tools ask"; Flags: waituntilterminated; Check: not WizardSilent
Filename: "{app}\Olfactometer.exe"; Description: "Open Olfactometer now"; Flags: nowait postinstall skipifsilent
; Reopens it after an update from within it (which runs this silently)
Filename: "{app}\Olfactometer.exe"; Flags: nowait; Check: WizardSilent

[UninstallRun]
; Takes this app's folder back out of PATH, if the "Command line tools" switch put it in
Filename: "{app}\Olfactometer.exe"; Parameters: "--cli-tools off"; Flags: waituntilterminated; RunOnceId: "CliToolsOff"

[Code]
function GetModuleHandle(Name: String): Cardinal;
  external 'GetModuleHandleW@kernel32.dll stdcall';
function GetProcAddress(Module: Cardinal; Name: AnsiString): Cardinal;
  external 'GetProcAddress@kernel32.dll stdcall';

{ Python 3.8 needs SetDefaultDllDirectories, which Windows 7 only has with update
  KB2533623 (or a later one including it). }
function InitializeSetup(): Boolean;
begin
  Result := True;
  if GetProcAddress(GetModuleHandle('kernel32.dll'), 'SetDefaultDllDirectories') = 0 then
  begin
    SuppressibleMsgBox('This computer needs Windows update KB2533623 (from Microsoft''s ' +
      'Update Catalog, which can be copied over on a USB drive) before Olfactometer can ' +
      'run. Install that, then run this installer again.', mbCriticalError, MB_OK, IDOK);
    Result := False;
  end;
end;
