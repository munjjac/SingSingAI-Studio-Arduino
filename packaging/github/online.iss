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
[Files]
#include FileList
[Icons]
Name: "{autoprograms}\SingSingAI Studio (Arduino)"; Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\Start-Studio.ps1"""; WorkingDir: "{app}"; IconFilename: "{app}\web\brand\app-icon.ico"; AppUserModelID: "SingSingAI.Studio"
[UninstallDelete]
Type: files; Name: "{app}\.runtime\online-runtime.id"
Type: filesandordirs; Name: "{app}\.runtime\python"
