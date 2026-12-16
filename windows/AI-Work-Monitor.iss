#define AppName "AI Work Monitor"
#define AppVersion "1.1.0"

[Setup]
AppId=AIWorkMonitor
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppName}
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\AI Work Monitor
DisableProgramGroupPage=yes
MinVersion=10.0
OutputDir=..\dist
OutputBaseFilename=AI-Work-Monitor-Setup

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"

[CustomMessages]
english.PythonRequired=Install Python 3.11 or newer with Tcl/Tk from python.org, then reopen this installer. Setup needs access to the python or py command.
korean.PythonRequired=python.org에서 Tcl/Tk를 포함한 Python 3.11 이상을 설치한 뒤 이 설치 프로그램을 다시 실행하세요. 설치 프로그램에서 python 또는 py 명령을 실행할 수 있어야 합니다.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dashboard.pyw"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\monitor.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\claude_hooks.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\monitor_hook.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\opener.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\sources.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\macwindow.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\pet.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\tray_win.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\win_entry.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\win_todos.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\pets\lamb\pet.json"; DestDir: "{app}\pets\lamb"; Flags: ignoreversion
Source: "..\pets\lamb\*.png"; DestDir: "{app}\pets\lamb"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{userprograms}\{#AppName}"; Filename: "{code:GetPythonw}"; Parameters: """{app}\dashboard.pyw"""; WorkingDir: "{app}"
Name: "{userdesktop}\{#AppName}"; Filename: "{code:GetPythonw}"; Parameters: """{app}\dashboard.pyw"""; WorkingDir: "{app}"; Tasks: desktopicon

[Code]
var
  Pythonw: String;

function ProbePython(const Exe, Options: String): String;
var
  ProbeFile, ProbeCommand: String;
  ExitCode: Integer;
  Paths: TArrayOfString;
begin
  Result := '';
  if Exe = '' then
    Exit;

  ProbeFile := ExpandConstant('{tmp}\pythonw.txt');
  ProbeCommand := 'import sys, tkinter; from pathlib import Path; ' +
    'assert sys.version_info >= (3, 11); tkinter.Tcl(); ' +
    'pythonw = Path(sys.executable).with_name(''pythonw.exe''); ' +
    'assert pythonw.is_file(); ' +
    'Path(sys.argv[1]).write_text(str(pythonw), encoding=''utf-8-sig'')';
  if Exec(Exe, Options + '-I -c "' + ProbeCommand + '" "' + ProbeFile + '"',
          ExpandConstant('{tmp}'), SW_HIDE, ewWaitUntilTerminated, ExitCode) then
    if ExitCode = 0 then
      if LoadStringsFromFile(ProbeFile, Paths) and (GetArrayLength(Paths) = 1) then
        Result := Paths[0];
  DeleteFile(ProbeFile);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  Pythonw := ProbePython(FileSearch('python.exe', GetEnv('PATH')), '');
  if Pythonw = '' then
    Pythonw := ProbePython(FileSearch('py.exe', ExpandConstant('{win};') + GetEnv('PATH')), '-3 ');
  if Pythonw = '' then
    Result := CustomMessage('PythonRequired');
end;

function GetPythonw(Param: String): String;
begin
  Result := Pythonw;
end;
