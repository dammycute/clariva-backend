; Clarriva Hub installer (Inno Setup 6). Built by build-installer.ps1, which passes /DStage=<folder>.
; Installs for the current Windows user only (no administrator needed for the program), into %LOCALAPPDATA%\Programs.
; The hub's data (database, results not yet sent, its own keys) is in %LOCALAPPDATA%\Clarriva Hub and is
; kept on update and, unless the person asks, on uninstall. Updating = running a newer installer.
;
; ONE administrator prompt, at the end of install, and only if something machine-wide is missing: the Windows
; Firewall rule that lets students' phones reach the hub, and the WebView2 runtime if the laptop lacks it
; (hub_desktop\machine_setup.py does both). An update that finds everything in place asks for nothing.
; Uninstall asks once more, to remove the firewall rule. See HUB_DESKTOP_APP_PLAN.md section 12.

#ifndef Stage
  #error Run build-installer.ps1, which passes /DStage=...
#endif

[Setup]
AppId={{6E0F3C2B-4C1A-4E7B-9C61-2B7A0C5D9E11}
AppName=Clarriva Hub
AppVersion=0.6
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
UninstallDisplayIcon={app}\Clarriva Hub.exe
SetupIconFile=..\..\..\hub_desktop\assets\clarriva.ico
CloseApplications=no

[Messages]
WelcomeLabel2=This installs Clarriva Hub on this laptop.%n%nNear the end, Windows will ask once for an administrator's permission. That one question lets students' phones reach the hub on the exam Wi-Fi. If you are not an administrator on this laptop, ask the person who is to type their password when Windows asks.

[Tasks]
Name: desktopicon; Description: "Put ""Clarriva Hub"" on the desktop"
Name: startup; Description: "Start Clarriva Hub when I sign in to Windows"; Flags: unchecked

[Files]
Source: "{#Stage}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[InstallDelete]
; An update replaces the code and pages completely, so no old file is left behind. Data is elsewhere.
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\web"
; Start-menu items of the old version (it used console launchers).
Type: files; Name: "{group}\Start Clarriva Hub.lnk"
Type: files; Name: "{group}\Stop Clarriva Hub.lnk"
Type: files; Name: "{group}\Allow Clarriva Hub through the firewall.lnk"
Type: files; Name: "{userdesktop}\Start Clarriva Hub.lnk"

[Icons]
; AppUserModelID ties the window's taskbar button to this shortcut, so the Clarriva icon shows and can be pinned.
Name: "{group}\Clarriva Hub"; Filename: "{app}\Clarriva Hub.exe"; WorkingDir: "{app}"; AppUserModelID: "Clarriva.Hub"
Name: "{group}\Uninstall Clarriva Hub"; Filename: "{uninstallexe}"
Name: "{userdesktop}\Clarriva Hub"; Filename: "{app}\Clarriva Hub.exe"; WorkingDir: "{app}"; AppUserModelID: "Clarriva.Hub"; Tasks: desktopicon
Name: "{userstartup}\Clarriva Hub"; Filename: "{app}\Clarriva Hub.exe"; WorkingDir: "{app}"; Tasks: startup

[Run]
Filename: "{app}\Clarriva Hub.exe"; Description: "Open Clarriva Hub now"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
; Python writes its own cache files (__pycache__) while the hub runs; remove the program folders whole.
; The data is in %LOCALAPPDATA%\Clarriva Hub, not here.
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\web"
Type: filesandordirs; Name: "{app}\redist"
Type: dirifempty; Name: "{app}"

[UninstallRun]
; Stop the hub before its files go.
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\app\hub_app\windows\stop-hub.ps1"""; Flags: runhidden waituntilterminated; RunOnceId: "StopHub"

[Code]
var
  DeleteData: Boolean;

function Python(): String;
begin
  Result := ExpandConstant('{app}\python\pythonw.exe');
end;

// The arguments for hub_desktop.machine_setup. Our programs are named so an old Windows "Block" rule for them is found.
function SetupArgs(Mode, ResultFile: String): String;
begin
  Result := '-m hub_desktop.machine_setup ' + Mode +
    ' --result "' + ResultFile + '"' +
    ' --program "' + ExpandConstant('{app}\python\python.exe') + '"' +
    ' --program "' + ExpandConstant('{app}\python\pythonw.exe') + '"' +
    ' --program "' + ExpandConstant('{app}\Clarriva Hub.exe') + '"';
  if FileExists(ExpandConstant('{app}\redist\MicrosoftEdgeWebview2Setup.exe')) then
    Result := Result + ' --bootstrapper "' + ExpandConstant('{app}\redist\MicrosoftEdgeWebview2Setup.exe') + '"';
end;

// Pulls "message" out of the small JSON result file (plain words, written by machine_setup).
function MessageFrom(ResultFile: String): String;
var
  Text: AnsiString;
  Start, Stop: Integer;
  Rest: String;
begin
  Result := '';
  if LoadStringFromFile(ResultFile, Text) then
  begin
    Start := Pos('"message": "', String(Text));
    if Start > 0 then
    begin
      Rest := Copy(String(Text), Start + 12, Length(Text));
      Stop := Pos('"', Rest);
      if Stop > 0 then Result := Copy(Rest, 1, Stop - 1);
    end;
  end;
end;

// Runs machine_setup as the normal user first. Only when it says something is missing (exit code 10) does the
// one administrator prompt appear. Nothing is shown if all is in place (an update).
procedure RunMachineSetup();
var
  Ran, Code: Integer;
  ResFile, Said: String;
begin
  ResFile := ExpandConstant('{tmp}\clarriva-setup.json');
  if Exec(Python(), SetupArgs('--check', ResFile), ExpandConstant('{app}\app'), SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 10) then
  begin
    DeleteFile(ResFile);
    if not ShellExec('runas', Python(), SetupArgs('--apply', ResFile), ExpandConstant('{app}\app'), SW_HIDE, ewWaitUntilTerminated, Ran) then
      Ran := 2;               // the person answered No to the Windows question, or Windows refused
    if Ran <> 0 then
    begin
      Said := MessageFrom(ResFile);
      if (Said = '') or (Ran = 2) then
        Said := 'Windows did not give administrator permission, so students'' phones cannot reach the hub yet.';
      SuppressibleMsgBox(Said + #13#10 + #13#10 + 'Clarriva Hub is installed. To finish, run the installer again and choose Yes ' +
        'when Windows asks, or ask the school''s IT person to allow Clarriva Hub on the school network.',
        mbInformation, MB_OK, IDOK);
    end;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then RunMachineSetup();
end;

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

// Uninstall removes the firewall rule too (the old version left it behind). Asks Windows once, and only if the
// rule is still there: the first try runs as the normal user and succeeds at once when there is nothing to remove.
procedure RemoveFirewallRule();
var
  Code, Ran: Integer;
  Args: String;
begin
  Args := '-m hub_desktop.machine_setup --remove';
  if Exec(Python(), Args, ExpandConstant('{app}\app'), SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 2) then
    ShellExec('runas', Python(), Args, ExpandConstant('{app}\app'), SW_HIDE, ewWaitUntilTerminated, Ran);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then RemoveFirewallRule();
  if (CurUninstallStep = usPostUninstall) and DeleteData then
    DelTree(ExpandConstant('{localappdata}\Clarriva Hub'), True, True, True);
end;
