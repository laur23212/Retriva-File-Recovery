; Inno Setup script - compiled by CI:  iscc /DAppVersion=0.1.0 packaging\windows\retriva.iss
#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif

[Setup]
AppId={{6E0D7B1C-4C61-4F57-9C1B-52A3B0F1D3A1}
AppName=Retriva File Recovery
AppVerName=Retriva File Recovery {#AppVersion}
AppVersion={#AppVersion}
AppPublisher=The Retriva contributors
AppPublisherURL=https://github.com/
DefaultDirName={autopf}\Retriva
DefaultGroupName=Retriva File Recovery
UninstallDisplayIcon={app}\Retriva.exe
OutputDir=..\..\dist
OutputBaseFilename=Retriva-Setup-{#AppVersion}-windows-x64
SetupIconFile=..\..\assets\retriva.ico
Compression=lzma2/max
SolidCompression=yes
ArchitecturesAllowed=x64compatible arm64
ArchitecturesInstallIn64BitMode=x64compatible arm64
PrivilegesRequired=admin
WizardStyle=modern
LicenseFile=..\..\LICENSE
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "contextmenu"; Description: "Add ""Scan for deleted files with Retriva"" to folder right-click menu"; GroupDescription: "Integration:"

[Files]
Source: "..\..\dist\Retriva\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{group}\Retriva File Recovery"; Filename: "{app}\Retriva.exe"
Name: "{group}\Uninstall Retriva File Recovery"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Retriva File Recovery"; Filename: "{app}\Retriva.exe"; Tasks: desktopicon

[Registry]
Root: HKCR; Subkey: "Directory\shell\Retriva"; ValueType: string; ValueName: ""; ValueData: "Scan for deleted files with Retriva"; Tasks: contextmenu; Flags: uninsdeletekey
Root: HKCR; Subkey: "Directory\shell\Retriva"; ValueType: string; ValueName: "Icon"; ValueData: "{app}\Retriva.exe"; Tasks: contextmenu
Root: HKCR; Subkey: "Directory\shell\Retriva\command"; ValueType: string; ValueName: ""; ValueData: """{app}\Retriva.exe"" --scan-folder ""%1"""; Tasks: contextmenu
Root: HKCR; Subkey: "Directory\Background\shell\Retriva"; ValueType: string; ValueName: ""; ValueData: "Scan this folder for deleted files with Retriva"; Tasks: contextmenu; Flags: uninsdeletekey
Root: HKCR; Subkey: "Directory\Background\shell\Retriva"; ValueType: string; ValueName: "Icon"; ValueData: "{app}\Retriva.exe"; Tasks: contextmenu
Root: HKCR; Subkey: "Directory\Background\shell\Retriva\command"; ValueType: string; ValueName: ""; ValueData: """{app}\Retriva.exe"" --scan-folder ""%V"""; Tasks: contextmenu

[Run]
Filename: "{app}\Retriva.exe"; Description: "Launch Retriva File Recovery"; Flags: nowait postinstall skipifsilent shellexec
