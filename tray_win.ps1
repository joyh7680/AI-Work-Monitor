# The notification area (tray) icon of AI Work Monitor on Windows.
#
# pet.py runs this script with PowerShell and talks to it through pipes, as it talks to
# pet_mac.swift on macOS. This script owns only the icon and its menu; the pet window
# stays in Tk. The file is saved as UTF-8 with a byte order mark, because Windows
# PowerShell 5.1 reads a script without one in the system code page and would garble
# the Korean menu.
# Usage: tray_win.ps1 <chosen pet folder> <skins folder> [more folders to list pets from...]
# stdin, one JSON object per line (other messages are ignored):
#   {"config": {"size": 1.0, "bubbles": true, "visible": true, "still": false}}
#   {"tasks": {"summary": "...", "items": [{"key": "...", "title": "...", "state": "..."}]}}
# stdout, one word per line, for the dashboard: dashboard, settings, quit,
#   open <task key>, size <scale>, bubbles 0|1, visible 0|1, still 0|1, pet <folder>.
# A left click on the icon opens the dashboard; the script ends when its input closes.

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
try {
    # A failing menu action must not open the Windows Forms error dialog.
    [System.Windows.Forms.Application]::SetUnhandledExceptionMode([System.Windows.Forms.UnhandledExceptionMode]::CatchException)
} catch { }
[System.Windows.Forms.Application]::add_ThreadException({ param($sender, $e) })
[System.Windows.Forms.Application]::EnableVisualStyles()

if ($args.Count -lt 2) { exit 2 }
$script:folder = [string]$args[0]
$script:skins = [string]$args[1]
# The menu lists the extra folders (built-in pets first), then the user's skins.
$script:roots = @($args | Select-Object -Skip 2) + @($script:skins)
$script:SIZES = @(@('작게', 0.75), @('보통', 1.0), @('크게', 1.25), @('아주 크게', 1.5))
$script:scale = 1.0
$script:bubbles = $true
$script:still = $false
$script:visible = $true
$script:summary = ''
$script:tasks = @()

# UTF-8 both ways, whatever the console code page is.
$script:utf8 = New-Object System.Text.UTF8Encoding $false
$script:reader = [System.IO.StreamReader]::new([Console]::OpenStandardInput(), $script:utf8)
$script:writer = [System.IO.StreamWriter]::new([Console]::OpenStandardOutput(), $script:utf8)
$script:writer.AutoFlush = $true
$script:writer.NewLine = "`n"

function Send-Word([string]$line) {
    try { $script:writer.WriteLine($line) } catch { }
}

function Test-DarkTheme {
    try {
        $key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize'
        return (Get-ItemProperty -Path $key -Name SystemUsesLightTheme -ErrorAction Stop).SystemUsesLightTheme -eq 0
    } catch { return $true }
}

function New-TrayIcon {
    # The same checklist symbol as the macOS menu bar icon: two rows of a dot and a line,
    # white on a dark taskbar and black on a light one. Drawn at 32 px for high-DPI screens.
    $bitmap = New-Object System.Drawing.Bitmap 32, 32
    $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
    $graphics.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $graphics.Clear([System.Drawing.Color]::Transparent)
    $color = if (Test-DarkTheme) { [System.Drawing.Color]::White } else { [System.Drawing.Color]::Black }
    $pen = New-Object System.Drawing.Pen $color, 3
    $pen.StartCap = $pen.EndCap = [System.Drawing.Drawing2D.LineCap]::Round
    foreach ($y in 9, 22) {
        $graphics.DrawEllipse($pen, 4, $y - 3, 6, 6)
        $graphics.DrawLine($pen, 15, $y, 28, $y)
    }
    $pen.Dispose()
    $graphics.Dispose()
    [System.Drawing.Icon]::FromHandle($bitmap.GetHicon())
}

function Get-PetName([string]$dir) {
    foreach ($file in 'pet.json', 'skin.json') {
        $path = [System.IO.Path]::Combine($dir, $file)
        if ([System.IO.File]::Exists($path)) {
            try {
                $name = ([System.IO.File]::ReadAllText($path, $script:utf8) | ConvertFrom-Json -ErrorAction Stop).name
                if ($name) { return [string]$name }
            } catch { }
        }
    }
    [System.IO.Path]::GetFileName($dir)
}

# Pet folders inside each listed folder that have pet.json or an idle picture.
function Get-Pets {
    $seen = @{}
    foreach ($root in $script:roots) {
        if (-not $root -or -not [System.IO.Directory]::Exists($root)) { continue }
        $key = [System.IO.Path]::GetFullPath($root).TrimEnd('\', '/').ToLowerInvariant()
        if ($seen.ContainsKey($key)) { continue }
        $seen[$key] = $true
        try {
            $dirs = @([System.IO.Directory]::GetDirectories($root) | Sort-Object { [System.IO.Path]::GetFileName($_) })
        } catch {
            continue
        }
        foreach ($dir in $dirs) {
            try {
                $files = @([System.IO.Directory]::GetFiles($dir) | ForEach-Object { [System.IO.Path]::GetFileName($_).ToLowerInvariant() })
            } catch {
                continue  # A folder that cannot be read is left out.
            }
            if ($files -contains 'pet.json' -or $files -contains 'idle.png' -or $files -contains 'idle.gif') {
                [pscustomobject]@{ Name = (Get-PetName $dir); Folder = $dir }
            }
        }
    }
}

function Test-SameFolder([string]$a, [string]$b) {
    try {
        $left = [System.IO.Path]::GetFullPath($a).TrimEnd('\', '/')
        $right = [System.IO.Path]::GetFullPath($b).TrimEnd('\', '/')
        return [string]::Equals($left, $right, [System.StringComparison]::OrdinalIgnoreCase)
    } catch {
        return $false
    }
}

# Each item carries its action in Tag ("emit:<word>", "size:<scale>", "pet:<folder>",
# "skins", "bubbles", "still" or "visible"), because a script block made inside a loop does not
# keep the loop's variables.
function Add-Item($items, [string]$text, [string]$action, [bool]$checked = $false) {
    $item = New-Object System.Windows.Forms.ToolStripMenuItem $text
    $item.Tag = $action
    $item.Checked = $checked
    $item.add_Click({ param($sender, $e) Invoke-Choice ([string]$sender.Tag) })
    [void]$items.Add($item)
}

function Invoke-Choice([string]$action) {
    $kind, $value = $action -split ':', 2
    switch ($kind) {
        'emit' { Send-Word $value }
        'size' {
            $script:scale = [double]::Parse($value, [System.Globalization.CultureInfo]::InvariantCulture)
            Send-Word ('size ' + $value)
        }
        'pet' {
            $script:folder = $value
            Send-Word ('pet ' + $value)
        }
        'skins' {
            try {
                [void][System.IO.Directory]::CreateDirectory($script:skins)
                [void][System.Diagnostics.Process]::Start('explorer.exe', '"' + $script:skins + '"')
            } catch { }
        }
        'bubbles' {
            $script:bubbles = -not $script:bubbles
            Send-Word ('bubbles ' + [int]$script:bubbles)
        }
        'still' {
            $script:still = -not $script:still
            Send-Word ('still ' + [int]$script:still)
        }
        'visible' {
            $script:visible = -not $script:visible
            Send-Word ('visible ' + [int]$script:visible)
        }
    }
}

# Rebuilt each time it opens, like the macOS menu, so it shows the latest tasks and pets.
function Update-Menu {
    $items = $script:menu.Items
    foreach ($old in @($items)) { $old.Dispose() }
    $items.Clear()
    $title = if ($script:summary) { $script:summary } else { '진행 중인 작업이 없습니다' }
    $label = New-Object System.Windows.Forms.ToolStripMenuItem $title
    $label.Enabled = $false
    [void]$items.Add($label)
    foreach ($task in @($script:tasks | Select-Object -First 8)) {
        $line = [string]$task.state + '  ·  ' + [string]$task.title
        if ($line.Length -gt 60) { $line = $line.Substring(0, 60) }
        Add-Item $items $line ('emit:open ' + [string]$task.key)
    }
    [void]$items.Add((New-Object System.Windows.Forms.ToolStripSeparator))
    Add-Item $items '대시보드 열기' 'emit:dashboard'
    [void]$items.Add((New-Object System.Windows.Forms.ToolStripSeparator))
    $pets = New-Object System.Windows.Forms.ToolStripMenuItem '펫 고르기'
    foreach ($entry in @(Get-Pets)) {
        Add-Item $pets.DropDownItems $entry.Name ('pet:' + $entry.Folder) (Test-SameFolder $entry.Folder $script:folder)
    }
    [void]$pets.DropDownItems.Add((New-Object System.Windows.Forms.ToolStripSeparator))
    Add-Item $pets.DropDownItems '스킨 폴더 열기' 'skins'
    [void]$items.Add($pets)
    $sizes = New-Object System.Windows.Forms.ToolStripMenuItem '펫 크기'
    foreach ($pair in $script:SIZES) {
        $value = ([double]$pair[1]).ToString([System.Globalization.CultureInfo]::InvariantCulture)
        Add-Item $sizes.DropDownItems $pair[0] ('size:' + $value) ([Math]::Abs($pair[1] - $script:scale) -lt 0.01)
    }
    [void]$items.Add($sizes)
    Add-Item $items '말풍선 보이기' 'bubbles' $script:bubbles
    Add-Item $items '제자리에 있기' 'still' $script:still
    Add-Item $items $(if ($script:visible) { '펫 숨기기' } else { '펫 보이기' }) 'visible'
    Add-Item $items '설정…' 'emit:settings'
    [void]$items.Add((New-Object System.Windows.Forms.ToolStripSeparator))
    Add-Item $items 'AI Work Monitor 종료' 'emit:quit'
}

function Read-Message([string]$line) {
    try {
        $message = $line | ConvertFrom-Json -ErrorAction Stop
    } catch {
        return
    }
    if ($null -eq $message) { return }
    $config = $message.config
    if ($null -ne $config) {
        if ($null -ne $config.size) {
            $size = [double]$config.size
            if (@($script:SIZES | Where-Object { [Math]::Abs($_[1] - $size) -lt 0.01 }).Count) { $script:scale = $size }
        }
        if ($null -ne $config.bubbles) { $script:bubbles = [bool]$config.bubbles }
        if ($null -ne $config.still) { $script:still = [bool]$config.still }
        if ($null -ne $config.visible) { $script:visible = [bool]$config.visible }
    }
    $list = $message.tasks
    if ($null -ne $list) {
        $script:summary = [string]$list.summary
        $script:tasks = @($list.items | Where-Object { $null -ne $_ })
        $tip = 'AI Work Monitor'
        if ($script:summary) { $tip += ' · ' + $script:summary }
        if ($tip.Length -gt 63) { $tip = $tip.Substring(0, 63) }  # NotifyIcon refuses 64 characters or more.
        $script:notify.Text = $tip
    }
}

function Stop-Tray {
    $script:timer.Stop()
    $script:notify.Visible = $false  # Otherwise the icon lingers until the pointer passes over it.
    $script:notify.Dispose()
    [System.Windows.Forms.Application]::Exit()
}

$script:menu = New-Object System.Windows.Forms.ContextMenuStrip
# Windows Forms cancels opening a menu that was empty; it is filled here, so open it anyway.
$script:menu.add_Opening({ param($sender, $e) Update-Menu; $e.Cancel = $false })
$script:notify = New-Object System.Windows.Forms.NotifyIcon
$script:notify.Icon = New-TrayIcon
$script:notify.Text = 'AI Work Monitor'
$script:notify.ContextMenuStrip = $script:menu
$script:notify.add_MouseClick({
    param($sender, $e)
    # A left click opens the same menu as a right click, like the macOS menu bar icon.
    if ($e.Button -eq [System.Windows.Forms.MouseButtons]::Left) {
        $show = [System.Windows.Forms.NotifyIcon].GetMethod('ShowContextMenu',
            [System.Reflection.BindingFlags]'Instance, NonPublic')
        if ($show) { $show.Invoke($script:notify, $null) }
    }
})

# Read stdin without blocking the message loop: a pending ReadLineAsync is checked by a
# timer on the UI thread, which handles each finished line and starts the next read.
$script:line = $script:reader.ReadLineAsync()
$script:timer = New-Object System.Windows.Forms.Timer
$script:timer.Interval = 100
$script:timer.add_Tick({
    try {
        while ($script:line.IsCompleted) {
            $text = $script:line.Result
            if ($null -eq $text) {
                Stop-Tray
                return
            }
            Read-Message $text
            $script:line = $script:reader.ReadLineAsync()
        }
    } catch {
        Stop-Tray  # The pipe broke: the dashboard is gone.
    }
})

Update-Menu
$script:notify.Visible = $true
$script:timer.Start()
[System.Windows.Forms.Application]::Run()
