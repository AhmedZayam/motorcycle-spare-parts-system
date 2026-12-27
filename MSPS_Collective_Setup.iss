#define MyAppName "Motorcycle Spare Parts System"
#define MyAppVersion "1.0.0"
#define MyAppExeName "MotorcycleSpareParts.exe"

[Setup]
AppId={{B1E4F6A2-9A2D-4C3B-8E71-6F3C5D2A9014}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
OutputDir=installer_output
OutputBaseFilename=MotorcycleSpareParts_Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\{#MyAppExeName}
SetupLogging=yes
Uninstallable=yes

[Files]
Source: "dist\MotorcycleSpareParts\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{commonprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"
Name: "{commondesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\{#MyAppExeName}"

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; Flags: postinstall nowait skipifsilent runasoriginaluser

; IMPORTANT:
; - The application is installed machine-wide under Program Files.
; - Start Menu and desktop shortcuts are created for all Windows users.
; - The application is launched as the original (non-elevated) Windows user.
; - Application data remains user-specific under each user's %LOCALAPPDATA%\MSPS.
; - No uninstall rule is defined for customer databases, backups, exports or invoices.
