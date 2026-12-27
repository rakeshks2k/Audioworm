; Audioworm Inno Setup 6 Installer Script (Per-User, 100% Offline)

#define MyAppName "Audioworm"
#ifndef MyAppVersion
#define MyAppVersion "1.0.0"
#endif
#define DashPos Pos("-", MyAppVersion)
#if DashPos > 0
  #define MyAppNumericVersion Copy(MyAppVersion, 1, DashPos - 1)
#else
  #define MyAppNumericVersion MyAppVersion
#endif
#define MyAppPublisher "Audioworm"
#define MyAppURL "https://github.com/rakeshks2k/Audioworm"
#define MyAppExeName "Audioworm.exe"

[Setup]
AppId={{8F9C3F7A-9B3C-4B3D-9E6D-7B4B6C2B9A10}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
#ifdef UseSignTool
SignTool=audioworm_sign $f
SignedUninstaller=yes
#endif
OutputDir=Output
OutputBaseFilename=Audioworm
SetupIconFile=..\assets\logo.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
LicenseFile=..\LICENSE
CloseApplications=yes
CloseApplicationsFilter=Audioworm.exe,zonos3-worker.exe
VersionInfoVersion={#MyAppNumericVersion}.0
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}
VersionInfoCompany={#MyAppPublisher}
VersionInfoDescription=Audioworm Offline Audiobook Reader & Generator Setup

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\dist\Audioworm\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    DataDir := ExpandConstant('{localappdata}\Audioworm');
    if (not UninstallSilent) and DirExists(DataDir) then
    begin
      if MsgBox('Do you want to keep your Audioworm audiobook library and settings?' + #13#10 + #13#10 + 'Choose Yes to keep your books, or No to remove all Audioworm data.', mbConfirmation, MB_YESNO) = IDNO then
      begin
        if not DelTree(DataDir, True, True, True) then
        begin
          MsgBox('Some files in "' + DataDir + '" could not be removed because they are in use. You can delete that folder manually after closing other programs.', mbInformation, MB_OK);
        end;
      end;
    end;
  end;
end;
