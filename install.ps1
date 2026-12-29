# AI 작업 현황 Windows 설치 스크립트. 다시 실행하면 최신 버전으로 업데이트합니다.
#   irm <이 파일 주소> | iex
# 환경 변수
#   AIWM_VERSION=v1.2.0-beta.1  특정 버전 설치(기본: 시험판을 포함한 최신 릴리스)
#   AIWM_ZIP=경로 또는 주소       내려받는 대신 이 ZIP 사용
#   AIWM_NO_DESKTOP=1           바탕 화면 바로 가기를 만들지 않음
#   AIWM_NO_LAUNCH=1            설치 후 앱을 열지 않음
$ErrorActionPreference = 'Stop'
$Repo = 'joyh7680/AI-Work-Monitor'
$Asset = 'AI-Work-Monitor-Windows.zip'
$AppName = 'AI Work Monitor'
$Dest = Join-Path $env:LOCALAPPDATA "Programs\$AppName"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

# iex로 실행하면 exit가 PowerShell 창을 닫으므로 throw로 멈춥니다.
function Fail($Message) { throw "오류: $Message" }

# 내장 Python을 포함하지 않은 이전 릴리스에서만 시스템 Python을 찾습니다.
function Find-LegacyPython {
    $Probe = 'import sys, tkinter; from pathlib import Path; assert sys.version_info >= (3, 11); tkinter.Tcl(); p = Path(sys.executable).with_name("pythonw.exe"); assert p.is_file(); print(p)'
    foreach ($Candidate in @(@('py', '-3'), @('python'))) {
        if (-not (Get-Command $Candidate[0] -ErrorAction SilentlyContinue)) { continue }
        $PyArgs = @($Candidate | Select-Object -Skip 1) + @('-I', '-c', $Probe)
        try { $Out = & $Candidate[0] @PyArgs 2>$null } catch { $Out = $null }
        if ($LASTEXITCODE -eq 0 -and $Out) { return "$Out".Trim() }
    }
    Fail '이전 버전에는 내장 Python이 없습니다. Tcl/Tk가 포함된 Python 3.11 이상을 설치하거나 내장 Python이 포함된 버전을 선택하세요.'
}

# 1. 내려받을 릴리스 정하기
$Tmp = Join-Path ([IO.Path]::GetTempPath()) ("aiwm-" + [Guid]::NewGuid())
New-Item -ItemType Directory -Path $Tmp | Out-Null
$Zip = Join-Path $Tmp 'app.zip'
try {
    if ($env:AIWM_ZIP) {
        if ($env:AIWM_ZIP -match '^https?://') { Invoke-WebRequest $env:AIWM_ZIP -OutFile $Zip -UseBasicParsing }
        else { Copy-Item $env:AIWM_ZIP $Zip }
    } else {
        $Tag = $env:AIWM_VERSION
        if (-not $Tag) {
            # releases/latest는 시험판을 건너뛰므로 목록의 첫 릴리스를 씁니다.
            $Tag = @(Invoke-RestMethod "https://api.github.com/repos/$Repo/releases?per_page=1" -UseBasicParsing)[0].tag_name
            if (-not $Tag) { Fail '최신 릴리스를 찾지 못했습니다. 인터넷 연결을 확인하세요.' }
        }
        Write-Host "설치할 버전: $Tag"
        Invoke-WebRequest "https://github.com/$Repo/releases/download/$Tag/$Asset" -OutFile $Zip -UseBasicParsing
    }
    Expand-Archive -Path $Zip -DestinationPath (Join-Path $Tmp 'unpacked') -Force
    $Source = Join-Path $Tmp "unpacked\$AppName"
    if (-not (Test-Path (Join-Path $Source 'dashboard.pyw'))) { Fail "ZIP 안에 '$AppName' 폴더가 없습니다." }
    $Runtime = Join-Path $Source 'runtime'
    if (Test-Path -LiteralPath $Runtime) {
        if (-not (Test-Path -LiteralPath (Join-Path $Runtime 'pythonw.exe') -PathType Leaf) -or
            -not (Test-Path -LiteralPath (Join-Path $Runtime 'python.exe') -PathType Leaf)) {
            Fail 'ZIP에 내장 Python 실행 파일이 빠져 있습니다.'
        }
        $Pythonw = Join-Path $Dest 'runtime\pythonw.exe'
    } else {
        $Pythonw = Find-LegacyPython
    }

    # 2. 실행 중인 같은 앱(현황판과 알림 영역 아이콘)을 닫고 바꾸기
    $Running = @(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and $_.CommandLine.Contains($Dest) })
    if ($Running.Count) {
        Write-Host '실행 중인 앱을 닫습니다.'
        $Running | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
        Start-Sleep -Seconds 1
    }
    if (Test-Path $Dest) { Remove-Item $Dest -Recurse -Force }
    New-Item -ItemType Directory -Path (Split-Path $Dest) -Force | Out-Null
    Copy-Item $Source $Dest -Recurse
} finally {
    Remove-Item $Tmp -Recurse -Force -ErrorAction SilentlyContinue
}

# 3. 시작 메뉴와 바탕 화면 바로 가기
$Shell = New-Object -ComObject WScript.Shell
$Links = @(Join-Path ([Environment]::GetFolderPath('Programs')) "$AppName.lnk")
if (-not $env:AIWM_NO_DESKTOP) { $Links += Join-Path ([Environment]::GetFolderPath('Desktop')) "$AppName.lnk" }
foreach ($Path in $Links) {
    $Link = $Shell.CreateShortcut($Path)
    $Link.TargetPath = $Pythonw
    $Link.Arguments = "`"$Dest\dashboard.pyw`""
    $Link.WorkingDirectory = $Dest
    if (Test-Path "$Dest\app.ico") { $Link.IconLocation = "$Dest\app.ico" }
    $Link.Save()
}
Write-Host "설치 완료: $Dest"
Write-Host ''
Write-Host "시작 메뉴에서 '$AppName'을 검색해 실행할 수 있습니다."
Write-Host "Claude Code 상태를 정확하게 보려면 앱의 설정(톱니바퀴) 버튼을 누르고 'Claude Code 훅 연결하기'를 선택하세요."
Write-Host '업데이트할 때는 같은 명령을 다시 실행하세요.'
if (-not $env:AIWM_NO_LAUNCH) { Start-Process -FilePath $Pythonw -ArgumentList "`"$Dest\dashboard.pyw`"" -WorkingDirectory $Dest }
