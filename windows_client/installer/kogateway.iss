; Установщик K.O. Gateway для Windows.
; Ставится в профиль пользователя: без UAC, без прав администратора.
; Сборка: ISCC.exe installer\kogateway.iss

#define AppName "K.O. Gateway"
#define AppVersion "0.3.0"
#define AppExe "KOGateway.exe"
#define AppUrl "https://auth.ko-gateway.ru"

[Setup]
AppId={{8E7F2C1A-5C3D-4B7A-9E61-2B4A0D7C93F1}
AppMutex=KOGateway.Windows.Single
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=K.O. Gateway
AppPublisherURL={#AppUrl}
AppSupportURL={#AppUrl}/download
AppUpdatesURL={#AppUrl}/download
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableWelcomePage=no
LicenseFile=license.txt
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\dist
OutputBaseFilename=KOGateway-Setup
SetupIconFile=kogateway.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no
SetupLogging=yes
MinVersion=10.0
VersionInfoVersion={#AppVersion}
VersionInfoProductName={#AppName}
VersionInfoDescription=Установщик K.O. Gateway
VersionInfoCompany=K.O. Gateway

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\target\release\{#AppExe}"; DestDir: "{app}"; Flags: ignoreversion
Source: "kogateway.ico"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"; IconFilename: "{app}\kogateway.ico"
Name: "{group}\Удалить {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; IconFilename: "{app}\kogateway.ico"; Tasks: desktopicon

; Схема kogateway:// работает сразу после установки: сайт открывает клиент
; и передаёт ссылку подписки в приложение.
[Registry]
Root: HKCU; Subkey: "Software\Classes\kogateway"; ValueType: string; ValueName: ""; ValueData: "URL:K.O. Gateway"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\kogateway"; ValueType: string; ValueName: "URL Protocol"; ValueData: ""; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\kogateway\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\kogateway.ico"
Root: HKCU; Subkey: "Software\Classes\kogateway\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#AppExe}"" ""%1"""; Flags: uninsdeletekey

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent
