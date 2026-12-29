; Inno Setup Script for Rems Dl
; Automatically detects and installs Microsoft Visual C++ 2015-2022 Redistributable (x64)

#define MyAppName "Rems Dl"
#define MyAppVersion "6.0.0"
#define MyAppPublisher "RemLover-Dev"
#define MyAppURL "https://github.com/RemLover-Dev/Rem-Dl"
#define MyAppExeName "Rems_Dl.exe"
#define MyAppAppUserModelID "RemLoverDev.RemsDl.App.1.0"

[Setup]
AppId={{D37E88A1-8E42-494E-91C7-55097B1A9908}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
AllowNoIcons=yes
LicenseFile=..\LICENSE
OutputDir=..\dist_installer
OutputBaseFilename=Rems-Dl-Windows-x64-Setup
SetupIconFile=..\icon\icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
MinVersion=10.0

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
; Application binaries and assets from PyInstaller build
Source: "..\dist\Rems_Dl\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

; Optional bundled VC++ Redistributable (downloaded by CI build or developer)
Source: "..\dependencies\vc_redist.x64.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall ignoreversion skipifsourcedoesntexist

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\_internal\icon\icon.ico"; AppUserModelID: "{#MyAppAppUserModelID}"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\_internal\icon\icon.ico"; Tasks: desktopicon; AppUserModelID: "{#MyAppAppUserModelID}"

[Run]
; Install VC++ Redistributable silently if needed and available in {tmp}
Filename: "{tmp}\vc_redist.x64.exe"; Parameters: "/install /passive /norestart"; StatusMsg: "Installing Microsoft Visual C++ 2015-2022 Redistributable (x64)..."; Flags: waituntilterminated; Check: ShouldInstallVCRedist

; Launch app after setup completion
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent runascurrentuser

[Code]
// Check if 64-bit Visual C++ 2015-2022 Redistributable is installed
function VCRedistNeedsInstall: Boolean;
var
  Installed: Cardinal;
begin
  Result := True;
  // Check native 64-bit registry key
  if RegQueryDWordValue(HKLM, 'SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64', 'Installed', Installed) then
  begin
    if Installed = 1 then
      Result := False;
  end;
  // Fallback to WOW6432Node
  if Result and RegQueryDWordValue(HKLM, 'SOFTWARE\WOW6432Node\Microsoft\VisualStudio\14.0\VC\Runtimes\x64', 'Installed', Installed) then
  begin
    if Installed = 1 then
      Result := False;
  end;
end;

function ShouldInstallVCRedist: Boolean;
begin
  Result := FileExists(ExpandConstant('{tmp}\vc_redist.x64.exe')) and VCRedistNeedsInstall();
end;

// No download fallback: the redistributable is bundled by CI (build.yml
// fetches it into dependencies\ and copies it beside the app). Executing
// a network-fetched binary at install time with no integrity check is
// exactly the supply-chain hole this removes; a build without the bundle
// simply fails to launch with the standard VC++ error.
