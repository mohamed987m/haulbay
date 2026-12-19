; Haulbay for Windows: Inno Setup 6 script.
; Machine-wide (T21, replaces the per-user install): one admin prompt at
; install, update and uninstall; 64-bit, so C:\Program Files\Haulbay. The app
; itself always runs as a standard user and makes its per-user parts (the
; start task, the login start) as that user.
; Built by tools\build_windows.ps1, which passes the version from
; app/__init__.py and the folder made by PyInstaller:
;   ISCC.exe /DAppVersion=<version> /DSourceDir=<repo>\dist\haulbay packaging\windows\haulbay.iss
; Unsigned for now; /DSIGN with an /Shaulbaysign=... sign tool signs it.

#ifndef AppVersion
  #error AppVersion is not set: build with tools\build_windows.ps1
#endif
#ifndef SourceDir
  #error SourceDir is not set: build with tools\build_windows.ps1
#endif
#ifndef AddonPage
  ; filled in once the add-on is listed; until then the add-ons manager
  #define AddonPage "about:addons"
#endif

[Setup]
; never change AppId: it is how an upgrade finds the installed copy
AppId={{3B0A11B0-C437-49EE-88F6-198DC68441D3}
AppName=Haulbay
AppVersion={#AppVersion}
AppVerName=Haulbay {#AppVersion}
AppPublisher=Haulbay
PrivilegesRequired=admin
DefaultDirName={autopf}\Haulbay
DisableProgramGroupPage=yes
DisableDirPage=auto
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
LicenseFile={#SourceDir}\THIRD_PARTY_LICENSES.txt
; setup.exe's own icon (the programs carry it from the spec)
SetupIconFile=haulbay.ico
UninstallDisplayIcon={app}\haulbay.exe
UninstallDisplayName=Haulbay
OutputBaseFilename=Haulbay-{#AppVersion}-setup
; the running app holds this mutex (app/platform/windows/lock.py)
; (Local\: this session's copy; another signed-in user's copy is not seen,
; and its files in use are left for a restart: a known limit)
AppMutex=Local\Haulbay-instance
CloseApplications=yes
#ifdef SIGN
SignTool=haulbaysign
SignedUninstaller=yes
#endif

[InstallDelete]
; an upgrade never keeps an older version's libraries
Type: filesandordirs; Name: "{app}\_internal"

[Files]
; uninsrestartdelete: a file still in use at uninstall goes at the next restart
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs uninsrestartdelete
; the Firefox manifest for every user; its host path is relative to it
Source: "haulbay.json"; DestDir: "{app}"; Flags: ignoreversion uninsrestartdelete

[Registry]
; Firefox reads its own user's key first, then this one (both registry views)
Root: HKLM; Subkey: "Software\Mozilla\NativeMessagingHosts\haulbay"; ValueType: string; ValueName: ""; ValueData: "{app}\haulbay.json"; Flags: uninsdeletekey

[Icons]
Name: "{autoprograms}\Haulbay"; Filename: "{app}\haulbay.exe"

[Run]
; as the user who started setup, not the admin: that user's "Haulbay start"
; task (the Firefox entry above is for every user)
Filename: "{app}\haulbay.exe"; Parameters: "--register"; Flags: runhidden waituntilterminated runasoriginaluser; StatusMsg: "Connecting Haulbay to your browsers..."
Filename: "firefox.exe"; Parameters: "{#AddonPage}"; Description: "Open the Haulbay add-on page in Firefox"; Flags: postinstall shellexec skipifsilent nowait unchecked
Filename: "{app}\haulbay.exe"; Description: "Start Haulbay"; Flags: postinstall skipifsilent nowait
; an update started by the app's "Restart to apply the update":
; Haulbay comes back as the user who started setup,
; never elevated (its files, its channel to the add-on)
Filename: "{app}\haulbay.exe"; Parameters: "--after-update"; Flags: postinstall runasoriginaluser nowait; Check: IsUpdateMode

[Code]
var
  PurgeData: Boolean;

{ the app starts setup with /HAULBAYUPDATE=<its
  updates folder>. }
function IsUpdateMode(): Boolean;
begin
  Result := ExpandConstant('{param:HAULBAYUPDATE|}') <> '';
end;

{ Runs only in the elevated setup, and before Inno's own AppMutex
  check. In update mode: tell the waiting app
  that the administrator prompt was accepted (it quits only then), then wait
  at most 10 minutes for it to close (it first lets a save in progress
  finish), since a silent run would otherwise abort on the mutex. Known
  limit: the setup file sits in the user's own folder, so a program running
  as that user could swap it during the administrator prompt. }
function InitializeSetup(): Boolean;
var
  Folder: String;
  Waited: Integer;
begin
  Result := True;
  Folder := ExpandConstant('{param:HAULBAYUPDATE|}');
  if Folder <> '' then
  begin
    if not SaveStringToFile(AddBackslash(Folder) + 'started', 'started', False) then
    begin
      { the app would wait for it in vain: stop now, nothing changed }
      Log('update mode: could not write the started file');
      Result := False;
      Exit;
    end;
    Waited := 0;
    while CheckForMutexes('Local\Haulbay-instance') and (Waited < 600) do
    begin
      Sleep(1000);
      Waited := Waited + 1;
    end;
  end;
end;

{ Firefox keeps haulbay-host.exe running from the program
  folder while the add-on is connected, so its files cannot be deleted.
  Counts (and with Terminate ends) ONLY haulbay.exe and haulbay-host.exe whose
  file is under the program folder: never Firefox, never anything outside it. }
function RunningPrograms(Terminate: Boolean): Integer;
var
  Locator, Service, Procs, Proc: Variant;
  I: Integer;
  Dir, Path: String;
begin
  Result := 0;
  Dir := Lowercase(AddBackslash(ExpandConstant('{app}')));
  try
    Locator := CreateOleObject('WbemScripting.SWbemLocator');
    Service := Locator.ConnectServer('.', 'root\CIMV2');
    Procs := Service.ExecQuery('SELECT ProcessId, ExecutablePath FROM Win32_Process WHERE Name = ''haulbay.exe'' OR Name = ''haulbay-host.exe''');
    for I := 0 to Procs.Count - 1 do
    begin
      Proc := Procs.ItemIndex(I);
      Path := '';
      if not VarIsNull(Proc.ExecutablePath) then
        Path := Proc.ExecutablePath;
      if (Path <> '') and (Pos(Dir, Lowercase(Path)) = 1) then
      begin
        Result := Result + 1;
        if Terminate then
          Proc.Terminate();
      end;
    end;
  except
    Log('could not list the running programs: ' + GetExceptionMessage);
  end;
end;

function InitializeUninstall(): Boolean;
var
  Waited: Integer;
begin
  Result := False;
  if UninstallSilent then
  begin
    { nobody to ask: end them, and again while waiting (at most 10 s): Firefox
      may start a new host after the first end }
    RunningPrograms(True);
    Waited := 0;
    while (RunningPrograms(True) > 0) and (Waited < 10) do
    begin
      Sleep(1000);
      Waited := Waited + 1;
    end;
  end
  else
    while RunningPrograms(False) > 0 do
      if MsgBox('Haulbay is still in use.' + #13#10#13#10 +
          'Close your browser and Haulbay first (a browser keeps a part of Haulbay open ' +
          'while its Haulbay add-on is connected), then press Retry.', mbError, MB_RETRYCANCEL) = IDCANCEL then
        Exit;
  PurgeData := False;
  if not UninstallSilent then
    PurgeData := MsgBox('Also remove your Haulbay settings and download history?' + #13#10#13#10 +
      'Your downloaded files are never removed.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
  Result := True;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ResultCode: Integer;
  Params: String;
begin
  { while the program is still there: the uninstalling account's login
    start and tasks (haulbay --unregister, T7); the HKLM key and the program
    folder go with the uninstaller. Known limit (T21): the uninstaller runs
    elevated, so when another account gave the admin password, that account
    is the one cleaned; other users' login start and tasks stay behind and
    point at the removed program (harmless); the same holds for the Chrome
    family's per-user keys }
  if CurUninstallStep = usUninstall then
  begin
    Params := '--unregister';
    if PurgeData then
      Params := Params + ' --purge';
    if not Exec(ExpandConstant('{app}\haulbay.exe'), Params, '', SW_HIDE, ewWaitUntilTerminated, ResultCode)
      or (ResultCode <> 0) then
      Log('haulbay --unregister did not finish (code ' + IntToStr(ResultCode) + ')');
  end;
end;
