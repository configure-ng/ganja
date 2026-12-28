; Bootstrapper around install.ps1 / uninstall.ps1. Owns only the shortcuts and the
; Add/Remove Programs entry. Build with build_installer.ps1.

#define AppName "Ganja"
#define AppPublisher "configure-ng"
#define AppURL "https://github.com/configure-ng/ganja"

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{0F840587-0065-4392-9265-066F0297E386}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
AppSupportURL={#AppURL}/issues
VersionInfoVersion={#AppVersion}

; Elevating would install uv's tools into the administrator's profile.
PrivilegesRequired=lowest

; Holds only the uninstaller and its helper; uv owns the package itself.
DefaultDirName={autopf}\{#AppName}
DisableDirPage=yes
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
UninstallDisplayIcon={app}\logo.ico

; winget's floor.
MinVersion=10.0.17763
ArchitecturesAllowed=x64compatible

OutputDir=..\..\dist
; No version in the name, so that the README can link to the latest release.
OutputBaseFilename={#AppName}-setup
SetupIconFile=..\..\ganja\static\icons\logo.ico
Compression=lzma2/max
WizardStyle=modern

; Captures the PowerShell output; the only record of a failed dependency install.
SetupLogging=yes

#define Wheel "ganja-" + AppVersion + "-py3-none-any.whl"

[Tasks]
Name: "aiaddon"; Description: "Make karaoke tracks of ordinary songs (downloads 6-8 GB, best with an NVIDIA or recent Radeon card)"; GroupDescription: "AI add-on:"; Flags: unchecked
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "headlessicon"; Description: "Create a headless (server only) shortcut"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; dontcopy: install.ps1 runs before the file copy step, from {tmp}.
Source: "install.ps1"; Flags: dontcopy
Source: "..\..\dist\{#Wheel}"; Flags: dontcopy
Source: "..\..\dist\constraints.txt"; Flags: dontcopy
Source: "uninstall.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\ganja\static\icons\logo.ico"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{code:GetExePath}"; IconFilename: "{app}\logo.ico"; Check: HaveExe
Name: "{group}\{#AppName} (headless)"; Filename: "{code:GetExePath}"; Parameters: "--headless"; IconFilename: "{app}\logo.ico"; Check: HaveExe
Name: "{autodesktop}\{#AppName}"; Filename: "{code:GetExePath}"; IconFilename: "{app}\logo.ico"; Tasks: desktopicon; Check: HaveExe
Name: "{autodesktop}\{#AppName} (headless)"; Filename: "{code:GetExePath}"; Parameters: "--headless"; IconFilename: "{app}\logo.ico"; Tasks: headlessicon; Check: HaveExe

[Run]
; Via Explorer: a child of Setup would inherit Setup's PATH, captured before winget ran.
Filename: "{win}\explorer.exe"; Parameters: """{code:GetExePath}"""; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent; Check: HaveExe

[Code]
function EnableWindow(Window: HWND; Enable: BOOL): BOOL; external 'EnableWindow@user32.dll stdcall';

var
  GanjaExe: String;
  PasswordPage: TInputQueryWizardPage;
  SkipModelsButton: TNewButton;

{ "ganja download-models" stops once this file exists. }
function StopFile: String;
begin
  Result := ExpandConstant('{tmp}\skip_models');
end;

procedure SkipModels(Sender: TObject);
begin
  SkipModelsButton.Enabled := False;
  SaveStringToFile(StopFile, '', False);
end;

{ Optional page: a blank field keeps Ganja open to everyone (the default). }
procedure InitializeWizard;
begin
  PasswordPage := CreateInputQueryPage(wpSelectTasks,
    'Admin password',
    'Secure Ganja (recommended)',
    'Set a password to restrict admin control. Leave blank to allow control ' +
    'to everyone.');
  PasswordPage.Add('Password:', True);
  PasswordPage.Add('Confirm password:', True);

  SkipModelsButton := TNewButton.Create(WizardForm);
  SkipModelsButton.Parent := WizardForm.InstallingPage;
  SkipModelsButton.Caption := 'Skip, and download with the first song';
  SkipModelsButton.Width := ScaleX(240);
  SkipModelsButton.Height := WizardForm.CancelButton.Height;
  SkipModelsButton.Top := WizardForm.ProgressGauge.Top + WizardForm.ProgressGauge.Height + ScaleY(16);
  SkipModelsButton.Visible := False;
  SkipModelsButton.OnClick := @SkipModels;
end;

{ Block the Next button when the two password fields disagree. Both blank is
  allowed - that is the skip-and-stay-open path. }
function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if (PasswordPage <> nil) and (CurPageID = PasswordPage.ID) then
    if PasswordPage.Values[0] <> PasswordPage.Values[1] then
    begin
      MsgBox('The passwords do not match. Please re-enter them.', mbError, MB_OK);
      Result := False;
    end;
end;

function HaveExe: Boolean;
begin
  Result := GanjaExe <> '';
end;

function GetExePath(Param: String): String;
begin
  Result := GanjaExe;
end;

{ Mirrors the script's console output onto the wizard, and into the log, which
  Setup leaves to a callback once there is one. }
procedure OnInstallOutput(const S: String; const Error, FirstLine: Boolean);
begin
  Log(S);
  if Trim(S) <> '' then
    WizardForm.StatusLabel.Caption := Copy(Trim(S), 1, 100);
end;

{ Setup takes no clicks while it waits for a program. This runs during the wait. }
procedure OnModelsOutput(const S: String; const Error, FirstLine: Boolean);
begin
  if FirstLine then
    EnableWindow(WizardForm.Handle, True);
  OnInstallOutput(S, Error, FirstLine);
end;

{ Runs during ssInstall so [Icons] can point at an executable that now exists. }
procedure RunInstallScript;
var
  ScriptPath, ExeOutFile, Params: String;
  RawPath: AnsiString;
  ResultCode: Integer;
begin
  ExtractTemporaryFile('install.ps1');
  ExtractTemporaryFile('{#Wheel}');
  ExtractTemporaryFile('constraints.txt');
  ScriptPath := ExpandConstant('{tmp}\install.ps1');
  ExeOutFile := ExpandConstant('{tmp}\ganja_exe.txt');

  { -File passes arguments as literal strings, so switches must be bare tokens. }
  Params := '-NoProfile -ExecutionPolicy Bypass -File "' + ScriptPath + '"' +
            ' -NoConfirm -NoShortcuts -ExePathOutFile "' + ExeOutFile + '"' +
            ' -Wheel "' + ExpandConstant('{tmp}\{#Wheel}') + '"' +
            ' -Constraints "' + ExpandConstant('{tmp}\constraints.txt') + '"';
  { Unticked, an upgrade still keeps an add-on that is there. }
  if WizardIsTaskSelected('aiaddon') then
    Params := Params + ' -AI';

  WizardForm.StatusLabel.Caption :=
    'Installing ffmpeg, deno and Ganja. This can take several minutes...';

  { winget writes progress with carriage returns, so capture stalls on big downloads. }
  WizardForm.ProgressGauge.Style := npbstMarquee;
  try
    if not ExecAndLogOutput('powershell.exe', Params, '', SW_HIDE, ewWaitUntilTerminated,
                            ResultCode, @OnInstallOutput) then
      RaiseException('Could not start PowerShell: ' + SysErrorMessage(DLLGetLastError));
  finally
    WizardForm.ProgressGauge.Style := npbstNormal;
  end;

  if ResultCode <> 0 then
    RaiseException('The Ganja install script failed with exit code ' +
                   IntToStr(ResultCode) + '.' + #13#10 + #13#10 +
                   'The full output is in:' + #13#10 + ExpandConstant('{log}'));

  if LoadStringFromFile(ExeOutFile, RawPath) then
    GanjaExe := Trim(String(RawPath));
end;

{ Feed the password over stdin via a temp file piped with cmd's "<", so it never
  reaches a command line. The subcommand no-ops if a password is already set. }
procedure SetAdminPassword;
var
  Password, PwFile: String;
  ResultCode: Integer;
begin
  if GanjaExe = '' then
    Exit;
  Password := PasswordPage.Values[0];
  if Trim(Password) = '' then
    Exit;

  PwFile := ExpandConstant('{tmp}\pk_pw.txt');
  if not SaveStringToFile(PwFile, Password, False) then
    Exit;
  try
    Exec(ExpandConstant('{cmd}'),
         '/c ""' + GanjaExe + '" set-admin-password < "' + PwFile + '""',
         '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  finally
    DeleteFile(PwFile);
  end;
end;

{ Ganja is installed by now, so nothing here stops Setup: what is skipped or fails
  downloads with the first song. Does nothing without the AI add-on, which an
  upgrade can have with its box unticked. }
procedure DownloadModels;
var
  ResultCode: Integer;
begin
  if GanjaExe = '' then
    Exit;
  WizardForm.StatusLabel.Caption := 'Downloading the AI models...';
  WizardForm.FilenameLabel.Caption := '';
  WizardForm.ProgressGauge.Style := npbstMarquee;
  SkipModelsButton.Visible := True;
  try
    if not ExecAndLogOutput(GanjaExe, 'download-models --stop-file "' + StopFile + '"', '',
                            SW_HIDE, ewWaitUntilTerminated, ResultCode, @OnModelsOutput) then
      Log('Could not start the model download: ' + SysErrorMessage(DLLGetLastError));
  finally
    SkipModelsButton.Visible := False;
    WizardForm.ProgressGauge.Style := npbstNormal;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
  begin
    RunInstallScript;
    SetAdminPassword;
  end
  else if CurStep = ssPostInstall then
    DownloadModels;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ScriptPath: String;
  ResultCode: Integer;
begin
  { usUninstall runs before the files are deleted, so uninstall.ps1 still exists. }
  if CurUninstallStep <> usUninstall then
    Exit;

  ScriptPath := ExpandConstant('{app}\uninstall.ps1');
  if not FileExists(ScriptPath) then
    Exit;

  if not Exec('powershell.exe',
              '-NoProfile -ExecutionPolicy Bypass -File "' + ScriptPath + '" -NoConfirm',
              '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    ResultCode := -1;

  if ResultCode <> 0 then
    MsgBox('The ganja package could not be removed automatically.' + #13#10 +
           'You can remove it by hand with:  uv tool uninstall ganja',
           mbError, MB_OK);
end;
