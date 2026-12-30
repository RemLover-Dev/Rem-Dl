; Inno Setup Script for Rems Dl
; Automatically detects and installs Microsoft Visual C++ 2015-2022 Redistributable (x64)

#define MyAppName "Rems Dl"
#define MyAppVersion "6.0.0"
#define MyAppPublisher "RemLover-Dev"
#define MyAppURL "https://github.com/RemLover-Dev/Rem-Dl"
#define MyAppExeName "Rems_Dl.exe"
#define MyAppAppUserModelID "RemLoverDev.RemsDl.App.1.0"

; Manifest check: fail the compile loudly instead of shipping an installer
; that bundles whatever happens to be in dist\ (or silently omits the
; VC++ runtime, leaving an app that will not launch).
#if !FileExists("..\dist\Rems_Dl\Rems_Dl.exe")
  #error "dist\Rems_Dl\Rems_Dl.exe missing - run the PyInstaller build first"
#endif
#if !FileExists("..\dist\Rems_Dl\_internal\icon\icon.ico")
  #error "dist\Rems_Dl\_internal\icon\icon.ico missing - incomplete PyInstaller output"
#endif
#if !FileExists("..\dependencies\vc_redist.x64.exe")
  #error "dependencies\vc_redist.x64.exe missing - bundle the VC++ redistributable before compiling the installer"
#endif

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

[InstallDelete]
; Upgrade hygiene: PyInstaller's _internal tree is replaced wholesale.
; Without this, files dropped/renamed between releases linger and can be
; picked up by the new build. User data outside _internal is untouched.
Type: filesandordirs; Name: "{app}\_internal"
; Stale portable-zip copy of the redistributable, if a previous manual
; install left one in the app folder.
Type: files; Name: "{app}\vc_redist.x64.exe"

[Files]
; Application binaries and assets from PyInstaller build. The redistributable
; is excluded here: it ships via {tmp} below, and a copy left in dist\ by
; the portable-zip step must not be bundled into the app folder.
Source: "..\dist\Rems_Dl\*"; DestDir: "{app}"; Excludes: "vc_redist.x64.exe,*.pdb,*.log"; Flags: ignoreversion recursesubdirs createallsubdirs

; Bundled VC++ Redistributable (downloaded by CI build or developer).
; No skipifsourcedoesntexist: a missing bundle fails the compile (see the
; #error guard above) instead of producing an installer whose app will
; not launch on a clean machine.
Source: "..\dependencies\vc_redist.x64.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\_internal\icon\icon.ico"; AppUserModelID: "{#MyAppAppUserModelID}"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\_internal\icon\icon.ico"; Tasks: desktopicon; AppUserModelID: "{#MyAppAppUserModelID}"

[Run]
; VC++ Redistributable is installed from [Code] PrepareToInstall, where its
; exit code is checked; a [Run] entry would ignore failure silently.

; Launch app after setup completion
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent runascurrentuser; Check: CanLaunchAfterInstall

[Code]
var
  RestartPending: Boolean;

// Postinstall launch must not run before a VC++-required restart:
// the runtime it needs is not usable until the machine reboots.
function CanLaunchAfterInstall: Boolean;
begin
  Result := not RestartPending;
end;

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

// Install the bundled VC++ Redistributable before copying app files, and
// abort setup loudly if it fails. Accepted exit codes: 0 (installed),
// 1638 (a newer/equal version is already present), 3010 (installed,
// restart required). Anything else means the app would not launch, so
// there is no point completing the install.
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
  RedistPath: String;
begin
  Result := '';
  if not VCRedistNeedsInstall() then
    Exit;
  ExtractTemporaryFile('vc_redist.x64.exe');
  RedistPath := ExpandConstant('{tmp}\vc_redist.x64.exe');
  if not FileExists(RedistPath) then
  begin
    Result := 'The bundled Microsoft Visual C++ Redistributable is missing ' +
      'from this installer. Please download the installer again.';
    Exit;
  end;
  if not Exec(RedistPath, '/install /passive /norestart', '',
       SW_SHOW, ewWaitUntilTerminated, ResultCode) then
  begin
    Result := 'Could not start the Microsoft Visual C++ Redistributable ' +
      'installer (error ' + IntToStr(ResultCode) + '). ' +
      'Rems Dl cannot run without it.';
    Exit;
  end;
  if ResultCode = 3010 then
  begin
    NeedsRestart := True;
    RestartPending := True;
  end
  else if (ResultCode <> 0) and (ResultCode <> 1638) then
    Result := 'Microsoft Visual C++ Redistributable installation failed ' +
      '(exit code ' + IntToStr(ResultCode) + '). ' +
      'Rems Dl cannot run without it; install it manually from ' +
      'https://aka.ms/vs/17/release/vc_redist.x64.exe and run setup again.';
end;

// No download fallback: the redistributable is bundled by CI (build.yml
// fetches it into dependencies\). Executing a network-fetched binary at
// install time with no integrity check is exactly the supply-chain hole
// this removes; a build without the bundle now fails at compile time
// (#error guard above) instead of failing to launch after install.
