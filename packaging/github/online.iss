#ifndef PayloadRoot
  #error Build with build_release.py
#endif
[Setup]
AppId={{8062D1CC-5655-4CF8-A98E-58A6118EF79B}
AppName=SingSingAI Studio (Arduino)
AppVersion={#ReleaseVersion}
AppPublisher=SingSingAI Studio
AppPublisherURL=https://singsingai.org
DefaultDirName={localappdata}\Programs\SingSingAI Studio Arduino
DefaultGroupName=SingSingAI Studio
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir={#ReleaseOutput}
OutputBaseFilename=SingSingAI-Studio-Arduino-{#ReleaseVersion}-Windows-x64-Setup
SetupIconFile={#PayloadRoot}\web\brand\app-icon.ico
UninstallDisplayIcon={app}\web\brand\app-icon.ico
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
[Messages]
WizardReady=Ready to install SingSingAI Studio
ReadyLabel1=Setup will prepare Studio and its runtime components over the internet. After setup, choose a local model in Studio to download it from Hugging Face.
[Files]
#include FileList
[Icons]
Name: "{autoprograms}\SingSingAI Studio (Arduino)"; Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\Start-Studio.ps1"""; WorkingDir: "{app}"; IconFilename: "{app}\web\brand\app-icon.ico"; AppUserModelID: "SingSingAI.Studio"
[UninstallDelete]
Type: files; Name: "{app}\.runtime\online-runtime.id"
Type: filesandordirs; Name: "{app}\.runtime\python"

[Code]
procedure PreparationOutput(const S: String; const Error, FirstLine: Boolean);
begin
  Log('Studio preparation: ' + S);
  if (Pos('Preparing', S) = 1) or (Pos('progress:', S) = 1) then
    WizardForm.StatusLabel.Caption := S;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ExitCode: Integer;
begin
  if CurStep <> ssPostInstall then Exit;
  WizardForm.StatusLabel.Caption := 'Preparing Python and local AI. The first download may take several minutes.';
  if not ExecAndLogOutput(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{app}\Start-Studio.ps1') + '" -PrepareOnly',
    ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, ExitCode, @PreparationOutput) or (ExitCode <> 0) then
  begin
    Log('Local AI preparation incomplete (' + IntToStr(ExitCode) + '). Start Studio to retry.');
    SuppressibleMsgBox('Studio files are installed. First-time setup could not finish. Check your internet connection and open Studio from the Start menu to retry.', mbInformation, MB_OK, IDOK);
  end;
end;
