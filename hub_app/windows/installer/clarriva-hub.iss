; Clarriva Hub installer (Inno Setup 6). Built by build-installer.ps1, which passes /DStage=<folder>.
; Installs for the current Windows user only (no administrator needed), into %LOCALAPPDATA%\Programs.
; The hub's data (database, results not yet sent, its own keys) is in %LOCALAPPDATA%\Clarriva Hub and is
; kept on update and, unless the person asks, on uninstall. Updating = running a newer installer.

#ifndef Stage
  #error Run build-installer.ps1, which passes /DStage=...
#endif

[Setup]
AppId={{6E0F3C2B-4C1A-4E7B-9C61-2B7A0C5D9E11}
AppName=Clarriva Hub
AppVersion=0.4
AppPublisher=Clarriva
DefaultDirName={localappdata}\Programs\Clarriva Hub
DisableDirPage=yes
DefaultGroupName=Clarriva Hub
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputBaseFilename=Clarriva Hub Setup
Compression=lzma2
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayName=Clarriva Hub
CloseApplications=no

[Tasks]
Name: desktopicon; Description: "Put ""Start Clarriva Hub"" on the desktop"

[Files]
Source: "{#Stage}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[InstallDelete]
; An update replaces the code and pages completely, so no old file is left behind. Data is elsewhere.
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\web"

[Icons]
Name: "{group}\Start Clarriva Hub"; Filename: "{app}\app\hub_app\windows\Start Clarriva Hub.cmd"; WorkingDir: "{app}\app"
Name: "{group}\Stop Clarriva Hub"; Filename: "{app}\app\hub_app\windows\Stop Clarriva Hub.cmd"; WorkingDir: "{app}\app"
Name: "{group}\Allow Clarriva Hub through the firewall"; Filename: "{app}\app\hub_app\windows\Allow Clarriva Hub through the firewall.cmd"; WorkingDir: "{app}\app"
Name: "{group}\Uninstall Clarriva Hub"; Filename: "{uninstallexe}"
Name: "{userdesktop}\Start Clarriva Hub"; Filename: "{app}\app\hub_app\windows\Start Clarriva Hub.cmd"; WorkingDir: "{app}\app"; Tasks: desktopicon

[Run]
Filename: "{app}\app\hub_app\windows\Start Clarriva Hub.cmd"; Description: "Start Clarriva Hub now"; Flags: postinstall nowait skipifsilent shellexec

[UninstallDelete]
; Python writes its own cache files (__pycache__) while the hub runs; remove the program folders whole.
; The data is in %LOCALAPPDATA%\Clarriva Hub, not here.
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\web"
Type: dirifempty; Name: "{app}"

[UninstallRun]
; Stop the hub before its files go.
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\app\hub_app\windows\stop-hub.ps1"""; Flags: runhidden waituntilterminated; RunOnceId: "StopHub"

[Code]
var
  DeleteData: Boolean;

function InitializeUninstall(): Boolean;
begin
  // SuppressibleMsgBox: a silent uninstall (/SUPPRESSMSGBOXES) takes the safe answer, No, without waiting.
  DeleteData := SuppressibleMsgBox('Also delete the hub''s data on this laptop?' + #13#10 + #13#10 +
    'This removes the exams downloaded to it and any results not yet sent to Clarriva. ' +
    'Choose No to keep them (for example, to install a newer version).',
    mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES;
  Result := True;
end;

// An update runs while the hub may be running: stop it first, or its files (python.exe) cannot be replaced.
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Stop: String;
  Code: Integer;
begin
  Stop := ExpandConstant('{app}\app\hub_app\windows\stop-hub.ps1');
  if FileExists(Stop) then
    Exec('powershell.exe', '-NoProfile -ExecutionPolicy Bypass -File "' + Stop + '"', '', SW_HIDE,
         ewWaitUntilTerminated, Code);
  Result := '';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usPostUninstall) and DeleteData then
    DelTree(ExpandConstant('{localappdata}\Clarriva Hub'), True, True, True);
end;
