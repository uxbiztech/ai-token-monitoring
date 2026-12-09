; Inno Setup script - AI Token Monitoring
#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif

[Setup]
AppId={{B6F3E1D2-5A47-4C0E-9C1B-7E2A6D40A9F1}
AppName=AI Token Monitoring
AppVersion={#AppVersion}
AppPublisher=UXBIZTECH
AppPublisherURL=https://uxbiztech.com
AppSupportURL=https://aitokenmonitoring.uxbiztech.com
DefaultDirName={autopf}\AI Token Monitoring
DefaultGroupName=AI Token Monitoring
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=installer_out
OutputBaseFilename=AI-Token-Monitoring-Setup
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\UBTTokenWidget.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked
Name: "startup"; Description: "Start automatically when Windows starts"; Flags: unchecked

[Files]
Source: "dist\UBTTokenWidget\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; Small console helper that Claude Code runs (status line / start / stop). Registered by the widget itself.
Source: "dist_hook\ubt-hook\*"; DestDir: "{app}\hook"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\AI Token Monitoring"; Filename: "{app}\UBTTokenWidget.exe"
Name: "{autodesktop}\AI Token Monitoring"; Filename: "{app}\UBTTokenWidget.exe"; Tasks: desktopicon
Name: "{userstartup}\AI Token Monitoring"; Filename: "{app}\UBTTokenWidget.exe"; Tasks: startup

[Run]
Filename: "{app}\UBTTokenWidget.exe"; Description: "Run AI Token Monitoring now"; Flags: nowait postinstall skipifsilent
; Auto-update (silent install): start the app again after updating
Filename: "{app}\UBTTokenWidget.exe"; Flags: nowait; Check: WizardSilent

[UninstallRun]
; Remove the entries this tool added to Claude Code settings (the original settings are restored)
Filename: "{app}\hook\ubt-hook.exe"; Parameters: "unregister"; Flags: runhidden; RunOnceId: "UnregisterClaudeHook"
