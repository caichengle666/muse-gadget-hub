<#
  Muse Gadget Windows：托盘状态、配对、启动、开机自启、日志、保持远程桌面活动。
  Muse-Gadget.bat 默认开控制中心，传 menu 打开数字菜单；Muse-Gadget.bat <1-17> 直达某项（编号和 Linux 菜单一致）。
  本文件须为 UTF-8 带 BOM（Windows PowerShell 5.1 才能正确读中文）。
#>
param([string]$Item = "")

$ErrorActionPreference = "Continue"
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Here
$Host.UI.RawUI.WindowTitle = "Muse Gadget Windows"
$StateDir = Join-Path $env:LOCALAPPDATA "MuseGadgetWin"
$LogFile = Join-Path $StateDir "windaemon.log"
$TaskName = "MuseGadgetWin"
$CommandsDir = if ($env:MUSEGADGET_COMMANDS_DIR) { $env:MUSEGADGET_COMMANDS_DIR } else { Join-Path $StateDir "commands" }

function Test-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    (New-Object Security.Principal.WindowsPrincipal $id).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
}

# Not admin: reopen this script elevated on the same item; $false here. When the
# UAC prompt is cancelled (or elevation fails) nothing was started: say so, set
# $script:AdminCancelled and still return $false, so callers skip their "done" message.
$script:AdminCancelled = $false
$ExitCancelled = 1223        # ERROR_CANCELLED: the control center shows "已取消"
function Request-Admin([string]$Number, [switch]$Hidden) {
    $script:AdminCancelled = $false     # a cancel earlier in this session does not count now
    if (Test-Admin) { return $true }
    $windowStyle = if ($Hidden) { "Hidden" } else { "Normal" }
    try {
        Start-Process powershell -Verb RunAs -WindowStyle $windowStyle -ErrorAction Stop -ArgumentList @(
            "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"", $Number)
    } catch {
        $script:AdminCancelled = $true
        Write-Host "已取消：没有获得管理员权限（UAC 被取消或拒绝），操作未执行。" -ForegroundColor Red
        return $false
    }
    return $false
}

# After Request-Admin handed the work to an elevated window (or was cancelled): end this one.
function Exit-AfterAdmin { if ($script:AdminCancelled) { exit $ExitCancelled }; exit }

function Get-Daemons {
    @(Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
        Where-Object { $_.CommandLine -like "*windaemon.py*" })
}

function Get-AutostartTask { Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue }

# 普通权限读不到管理员进程的命令行，所以自启任务的状态也要算上。
function Test-Running {
    $task = Get-AutostartTask
    if ($task -and $task.State -eq "Running") { return $true }
    if ((Get-Daemons).Count -gt 0) { return $true }
    try {
        $file = Join-Path $StateDir "daemon-status.json"
        if (-not (Test-Path $file)) { return $false }
        $status = Get-Content -LiteralPath $file -Raw -Encoding UTF8 | ConvertFrom-Json
        $age = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() - [long]$status.updated_at
        if ($age -lt 0 -or $age -gt 10 -or [int]$status.pid -le 0) { return $false }
        $process = Get-Process -Id ([int]$status.pid) -ErrorAction SilentlyContinue
        if (-not $process) { return $false }
        $expectedStart = [DateTimeOffset]::FromUnixTimeSeconds([long]$status.started_at).UtcDateTime
        return [Math]::Abs(($process.StartTime.ToUniversalTime() - $expectedStart).TotalSeconds) -le 5
    } catch { return $false }
}

function Show-Status {
    $task = Get-AutostartTask
    $paired = Test-Path (Join-Path $StateDir "pairing.json")
    Write-Host ("  配对：    " + $(if ($paired) { "已配对" } else { "未配对" }))
    Write-Host ("  开机自启：" + $(if ($task) { "已安装（" + $task.Principal.RunLevel + "）" } else { "未安装" }))
    Write-Host ("  守护进程：" + $(if (Test-Running) { "运行中" } else { "未运行" }))
}

function Get-ControlSnapshot {
    $file = Join-Path $StateDir "control-status.json"
    if (-not (Test-Path $file)) { return $null }
    try {
        $snapshot = Get-Content -LiteralPath $file -Raw -Encoding UTF8 | ConvertFrom-Json
        $age = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() - [long]$snapshot.updated_at
        if ($age -lt 0 -or $age -gt 10) { return $null }
        return $snapshot
    } catch { return $null }
}

function New-MuseRoundedPath([int]$X, [int]$Y, [int]$Width, [int]$Height, [int]$Radius) {
    $path = [System.Drawing.Drawing2D.GraphicsPath]::new()
    $diameter = [Math]::Max(2, $Radius * 2)
    $path.AddArc($X, $Y, $diameter, $diameter, 180, 90)
    $path.AddArc($X + $Width - $diameter, $Y, $diameter, $diameter, 270, 90)
    $path.AddArc($X + $Width - $diameter, $Y + $Height - $diameter, $diameter, $diameter, 0, 90)
    $path.AddArc($X, $Y + $Height - $diameter, $diameter, $diameter, 90, 90)
    $path.CloseFigure()
    return $path
}

function Get-PairedAccountNames {
    $names = @()
    if (Test-Path (Join-Path $StateDir "pairing.json")) { $names += "main" }
    $extra = Join-Path $StateDir "accounts"
    if (Test-Path $extra) {
        $accountDirs = @(Get-ChildItem -LiteralPath $extra -Directory | Sort-Object Name)
        foreach ($accountDir in $accountDirs) {
            if (Test-Path (Join-Path $accountDir.FullName "pairing.json")) { $names += $accountDir.Name }
        }
    }
    return $names
}

# Every account here by the test 添加账号 uses to refuse a name (a pairing or a saved SDK
# token; musegadget.transfer.existing_names): what pickers of an existing account list, so an
# account added with only its token can be managed, re-paired, exported or deleted.
function Get-ExistingAccountNames {
    $names = @()
    if ((Test-Path (Join-Path $StateDir "pairing.json")) -or (Test-Path (Join-Path $StateDir "sdk_token"))) { $names += "main" }
    $extra = Join-Path $StateDir "accounts"
    if (Test-Path $extra) {
        foreach ($accountDir in @(Get-ChildItem -LiteralPath $extra -Directory | Sort-Object Name)) {
            if ($accountDir.Name -cnotmatch '^[A-Za-z0-9_-]{1,32}$' -or $accountDir.Name -eq "main") { continue }
            if ((Test-Path (Join-Path $accountDir.FullName "pairing.json")) -or (Test-Path (Join-Path $accountDir.FullName "sdk_token"))) { $names += $accountDir.Name }
        }
    }
    return $names
}

# How every screen shows an account (same rule as config.display_names in Python):
# its Muse's name (muse.json in the account folder), else the account id; a name
# shown for several accounts gets 1, 2, 3... after it. notes.json holds the owner's notes.
function Get-AccountView([switch]$All) {
    $notes = @{}
    $notesFile = Join-Path $StateDir "notes.json"
    if (Test-Path $notesFile) {
        try { (Get-Content -LiteralPath $notesFile -Raw -Encoding UTF8 | ConvertFrom-Json).PSObject.Properties |
              ForEach-Object { $notes[$_.Name] = ([string]$_.Value).Trim() } } catch {}
    }
    $rows = @()
    $ids = if ($All) { @(Get-ExistingAccountNames) } else { @(Get-PairedAccountNames) }
    foreach ($name in $ids) {
        $dir = if ($name -eq "main") { $StateDir } else { Join-Path (Join-Path $StateDir "accounts") $name }
        $muse = ""
        $museFile = Join-Path $dir "muse.json"
        if (Test-Path $museFile) {
            try { $muse = ([string](Get-Content -LiteralPath $museFile -Raw -Encoding UTF8 | ConvertFrom-Json).muse_name).Trim() } catch {}
        }
        $note = [string]$notes[$name]
        if ($All -and -not (Test-Path (Join-Path $dir "pairing.json"))) { $note = if ($note) { "$note · 只有 SDK token，还没配对" } else { "只有 SDK token，还没配对" } }
        $rows += [pscustomobject]@{ name = $name; label = $(if ($muse) { $muse } else { $name }); note = $note }
    }
    $counts = @{}; $seen = @{}
    foreach ($r in $rows) { $counts[$r.label] = 1 + [int]$counts[$r.label] }
    foreach ($r in $rows) {
        if ($counts[$r.label] -gt 1) { $seen[$r.label] = 1 + [int]$seen[$r.label]; $r.label = $r.label + $seen[$r.label] }
    }
    return $rows
}

# "小弟1（main） · 书房那台": the shown name, the id when it differs, and the note.
function Format-Account($Account) {
    $label = [string]$Account.label
    if (-not $label) { $label = [string]$Account.name }
    $text = if ($label -eq [string]$Account.name) { $label } else { "$label（$($Account.name)）" }
    if ($Account.note) { $text += " · $($Account.note)" }
    return $text
}

# "小弟1 · 书房那台": for status displays, where the id stays out of sight.
function Format-AccountShort($Account) {
    $label = [string]$Account.label
    if (-not $label) { $label = [string]$Account.name }
    if ($Account.note) { $label += " · $($Account.note)" }
    return $label
}

function Start-Tray {
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    [System.Windows.Forms.Application]::EnableVisualStyles()

    $form = New-Object System.Windows.Forms.Form
    $form.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::None
    $form.ShowInTaskbar = $false
    $form.StartPosition = [System.Windows.Forms.FormStartPosition]::Manual
    $form.ClientSize = [System.Drawing.Size]::new(390, 580)
    $form.BackColor = [System.Drawing.Color]::FromArgb(13, 15, 20)
    $form.TopMost = $true
    $form.add_Shown({ $form.Hide() }.GetNewClosure())
    $formPath = New-MuseRoundedPath 0 0 390 580 22
    $form.Region = [System.Drawing.Region]::new($formPath)
    $formPath.Dispose()

    $trayIconPath = Join-Path $Here "windows\muse-gadget.ico"
    $ownsTrayIcon = $false
    if (Test-Path $trayIconPath) {
        $trayIcon = [System.Drawing.Icon]::new($trayIconPath)
        $ownsTrayIcon = $true
    } else {
        $trayIcon = [System.Drawing.SystemIcons]::Application
    }
    $logoBitmap = $trayIcon.ToBitmap()
    $menu = New-Object System.Windows.Forms.ContextMenuStrip
    $icon = New-Object System.Windows.Forms.NotifyIcon
    $icon.Icon = $trayIcon
    $icon.Text = "Muse Gadget · 左键打开面板，右键菜单"
    $icon.ContextMenuStrip = $menu
    $icon.Visible = $true

    $makeCard = {
        param([int]$X, [int]$Y, [int]$Width, [int]$Height, [int]$Radius = 15)
        $card = New-Object System.Windows.Forms.Panel
        $card.Location = [System.Drawing.Point]::new($X, $Y)
        $card.Size = [System.Drawing.Size]::new($Width, $Height)
        $card.BackColor = [System.Drawing.Color]::FromArgb(23, 26, 33)
        $card.add_Paint({
            param($sender, $e)
            $e.Graphics.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
            $rect = [System.Drawing.Rectangle]::new(0, 0, ($sender.Width - 1), ($sender.Height - 1))
            $path = New-MuseRoundedPath 0 0 ($sender.Width - 1) ($sender.Height - 1) $Radius
            $fill = [System.Drawing.SolidBrush]::new([System.Drawing.Color]::FromArgb(23, 26, 33))
            $border = [System.Drawing.Pen]::new([System.Drawing.Color]::FromArgb(38, 43, 53), 1)
            $e.Graphics.FillPath($fill, $path)
            $e.Graphics.DrawPath($border, $path)
            $fill.Dispose()
            $border.Dispose()
            $path.Dispose()
        }.GetNewClosure())
        return $card
    }.GetNewClosure()

    $header = New-Object System.Windows.Forms.Panel
    $header.Location = [System.Drawing.Point]::new(0, 0)
    $header.Size = [System.Drawing.Size]::new(390, 122)
    $header.BackColor = [System.Drawing.Color]::FromArgb(49, 46, 129)
    $header.add_Paint({
        param($sender, $e)
        $g = $e.Graphics
        $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
        $path = New-MuseRoundedPath 0 0 $sender.Width ($sender.Height + 18) 22
        $rect = [System.Drawing.Rectangle]::new(0, 0, $sender.Width, ($sender.Height + 18))
        $brush = [System.Drawing.Drawing2D.LinearGradientBrush]::new(
            $rect, [System.Drawing.Color]::FromArgb(49, 46, 129), [System.Drawing.Color]::FromArgb(88, 28, 135), 12)
        $g.FillPath($brush, $path)
        $g.DrawImage($logoBitmap, 20, 21, 48, 48)
        $titleFont = [System.Drawing.Font]::new("Segoe UI", 18, [System.Drawing.FontStyle]::Bold)
        $subFont = [System.Drawing.Font]::new("Segoe UI", 9.5, [System.Drawing.FontStyle]::Regular)
        $white = [System.Drawing.SolidBrush]::new([System.Drawing.Color]::FromArgb(248, 248, 255))
        $soft = [System.Drawing.SolidBrush]::new([System.Drawing.Color]::FromArgb(220, 216, 245))
        $g.DrawString("Muse Gadget", $titleFont, $white, 82, 23)
        $g.DrawString("Windows 控制中心", $subFont, $soft, 83, 53)
        $g.DrawString("多账号连接  ·  实时控制状态", $subFont, $soft, 22, 88)
        $titleFont.Dispose()
        $subFont.Dispose()
        $white.Dispose()
        $soft.Dispose()
        $brush.Dispose()
        $path.Dispose()
    }.GetNewClosure())
    [void]$form.Controls.Add($header)

    $statusCard = & $makeCard 16 134 358 70
    $statusDot = New-Object System.Windows.Forms.Panel
    $statusDot.Location = [System.Drawing.Point]::new(17, 27)
    $statusDot.Size = [System.Drawing.Size]::new(12, 12)
    $statusDot.BackColor = [System.Drawing.Color]::FromArgb(245, 158, 11)
    $statusDot.add_Paint({
        param($sender, $e)
        $e.Graphics.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
        $brush = [System.Drawing.SolidBrush]::new($sender.BackColor)
        $e.Graphics.FillEllipse($brush, 1, 1, 10, 10)
        $brush.Dispose()
    }.GetNewClosure())
    $daemonLabel = New-Object System.Windows.Forms.Label
    $daemonLabel.Location = [System.Drawing.Point]::new(38, 12)
    $daemonLabel.Size = [System.Drawing.Size]::new(300, 24)
    $daemonLabel.Font = [System.Drawing.Font]::new("Segoe UI", 10.5, [System.Drawing.FontStyle]::Bold)
    $daemonLabel.ForeColor = [System.Drawing.Color]::FromArgb(241, 242, 245)
    $daemonLabel.BackColor = [System.Drawing.Color]::Transparent
    $daemonLabel.Text = "正在读取守护进程状态…"
    $statusDetails = New-Object System.Windows.Forms.Label
    $statusDetails.Location = [System.Drawing.Point]::new(38, 38)
    $statusDetails.Size = [System.Drawing.Size]::new(302, 20)
    $statusDetails.Font = [System.Drawing.Font]::new("Segoe UI", 8.5)
    $statusDetails.ForeColor = [System.Drawing.Color]::FromArgb(142, 149, 163)
    $statusDetails.BackColor = [System.Drawing.Color]::Transparent
    $statusDetails.Text = ""
    [void]$statusCard.Controls.Add($statusDot)
    [void]$statusCard.Controls.Add($daemonLabel)
    [void]$statusCard.Controls.Add($statusDetails)
    [void]$form.Controls.Add($statusCard)

    $sectionTitle = New-Object System.Windows.Forms.Label
    $sectionTitle.Location = [System.Drawing.Point]::new(20, 216)
    $sectionTitle.Size = [System.Drawing.Size]::new(160, 21)
    $sectionTitle.Font = [System.Drawing.Font]::new("Segoe UI", 10, [System.Drawing.FontStyle]::Bold)
    $sectionTitle.ForeColor = [System.Drawing.Color]::FromArgb(241, 242, 245)
    $sectionTitle.BackColor = [System.Drawing.Color]::Transparent
    $sectionTitle.Text = "账号状态"
    $accountCountLabel = New-Object System.Windows.Forms.Label
    $accountCountLabel.Location = [System.Drawing.Point]::new(200, 217)
    $accountCountLabel.Size = [System.Drawing.Size]::new(170, 20)
    $accountCountLabel.TextAlign = [System.Drawing.ContentAlignment]::MiddleRight
    $accountCountLabel.Font = [System.Drawing.Font]::new("Segoe UI", 8.5)
    $accountCountLabel.ForeColor = [System.Drawing.Color]::FromArgb(142, 149, 163)
    $accountCountLabel.BackColor = [System.Drawing.Color]::Transparent
    [void]$form.Controls.Add($sectionTitle)
    [void]$form.Controls.Add($accountCountLabel)

    $accountPanel = New-Object System.Windows.Forms.FlowLayoutPanel
    $accountPanel.Location = [System.Drawing.Point]::new(16, 240)
    $accountPanel.Size = [System.Drawing.Size]::new(358, 174)
    $accountPanel.FlowDirection = [System.Windows.Forms.FlowDirection]::TopDown
    $accountPanel.WrapContents = $false
    $accountPanel.AutoScroll = $true
    $accountPanel.BackColor = [System.Drawing.Color]::FromArgb(13, 15, 20)
    $accountPanel.Padding = [System.Windows.Forms.Padding]::new(0)
    $accountPanel.Margin = [System.Windows.Forms.Padding]::new(0)
    [void]$form.Controls.Add($accountPanel)

    $controllerCard = & $makeCard 16 426 358 58
    $controllerTitle = New-Object System.Windows.Forms.Label
    $controllerTitle.Location = [System.Drawing.Point]::new(14, 9)
    $controllerTitle.Size = [System.Drawing.Size]::new(320, 17)
    $controllerTitle.Font = [System.Drawing.Font]::new("Segoe UI", 8.5)
    $controllerTitle.ForeColor = [System.Drawing.Color]::FromArgb(142, 149, 163)
    $controllerTitle.BackColor = [System.Drawing.Color]::Transparent
    $controllerTitle.Text = "当前键鼠控制者"
    $controllerValue = New-Object System.Windows.Forms.Label
    $controllerValue.Location = [System.Drawing.Point]::new(14, 28)
    $controllerValue.Size = [System.Drawing.Size]::new(330, 20)
    $controllerValue.Font = [System.Drawing.Font]::new("Segoe UI", 9.5, [System.Drawing.FontStyle]::Bold)
    $controllerValue.ForeColor = [System.Drawing.Color]::FromArgb(241, 242, 245)
    $controllerValue.BackColor = [System.Drawing.Color]::Transparent
    [void]$controllerCard.Controls.Add($controllerTitle)
    [void]$controllerCard.Controls.Add($controllerValue)
    [void]$form.Controls.Add($controllerCard)

    $makeButton = {
        param([string]$Text, [int]$X, [int]$Width, [System.Drawing.Color]$Color, [System.Drawing.Color]$TextColor)
        $button = New-Object System.Windows.Forms.Button
        $button.Location = [System.Drawing.Point]::new($X, 498)
        $button.Size = [System.Drawing.Size]::new($Width, 42)
        $button.Text = $Text
        $button.Font = [System.Drawing.Font]::new("Segoe UI", 9, [System.Drawing.FontStyle]::Bold)
        $button.ForeColor = $TextColor
        $button.BackColor = $Color
        $button.FlatStyle = [System.Windows.Forms.FlatStyle]::Flat
        $button.FlatAppearance.BorderSize = 0
        $button.UseVisualStyleBackColor = $false
        $button.Region = [System.Drawing.Region]::new((New-MuseRoundedPath 0 0 $Width 42 12))
        return $button
    }.GetNewClosure()
    $primaryButton = & $makeButton "启动守护进程" 16 150 ([System.Drawing.Color]::FromArgb(99, 102, 241)) ([System.Drawing.Color]::White)
    $menuButton = & $makeButton "数字管理菜单" 176 122 ([System.Drawing.Color]::FromArgb(35, 39, 49)) ([System.Drawing.Color]::FromArgb(220, 222, 230))
    $logsButton = & $makeButton "日志" 308 66 ([System.Drawing.Color]::FromArgb(35, 39, 49)) ([System.Drawing.Color]::FromArgb(220, 222, 230))
    [void]$form.Controls.Add($primaryButton)
    [void]$form.Controls.Add($menuButton)
    [void]$form.Controls.Add($logsButton)
    $hint = New-Object System.Windows.Forms.Label
    $hint.Location = [System.Drawing.Point]::new(18, 550)
    $hint.Size = [System.Drawing.Size]::new(350, 18)
    $hint.TextAlign = [System.Drawing.ContentAlignment]::MiddleCenter
    $hint.Font = [System.Drawing.Font]::new("Segoe UI", 8)
    $hint.ForeColor = [System.Drawing.Color]::FromArgb(105, 112, 126)
    $hint.BackColor = [System.Drawing.Color]::Transparent
    $hint.Text = "左键托盘图标打开面板  ·  右键查看快捷操作"
    [void]$form.Controls.Add($hint)

    $renderAccounts = {
        param($Snapshot, $PairedNames)
        $accountPanel.SuspendLayout()
        foreach ($oldControl in @($accountPanel.Controls)) { $oldControl.Dispose() }
        $accountPanel.Controls.Clear()
        $displayAccounts = @()
        if ($null -ne $Snapshot -and @($Snapshot.accounts).Count -gt 0) {
            $displayAccounts = @($Snapshot.accounts)
        } else {
            foreach ($view in @(Get-AccountView)) {
                $displayAccounts += [pscustomobject]@{
                    name = $view.name; label = $view.label; note = $view.note
                    connected = $null; primary = $false; recent_commands = @()
                }
            }
        }
        if ($displayAccounts.Count -eq 0) {
            $empty = New-Object System.Windows.Forms.Label
            $empty.Size = [System.Drawing.Size]::new(340, 68)
            $empty.Margin = [System.Windows.Forms.Padding]::new(8, 8, 0, 0)
            $empty.TextAlign = [System.Drawing.ContentAlignment]::MiddleCenter
            $empty.Font = [System.Drawing.Font]::new("Segoe UI", 9)
            $empty.ForeColor = [System.Drawing.Color]::FromArgb(142, 149, 163)
            $empty.Text = "尚未配对账号 · 可从数字管理菜单开始配对"
            [void]$accountPanel.Controls.Add($empty)
        }
        foreach ($account in $displayAccounts) {
            $accountName = if ($account.name) { Format-AccountShort $account } else { "Muse 账号" }
            $cardWidth = [Math]::Max(300, ($accountPanel.ClientSize.Width - 20))
            $accountCard = & $makeCard 0 0 $cardWidth 74 13
            $accountCard.Margin = [System.Windows.Forms.Padding]::new(0, 0, 0, 8)
            $nameLabel = New-Object System.Windows.Forms.Label
            $nameLabel.Location = [System.Drawing.Point]::new(12, 8)
            $nameLabel.Size = [System.Drawing.Size]::new(($cardWidth - 118), 21)
            $nameLabel.Font = [System.Drawing.Font]::new("Segoe UI", 9.5, [System.Drawing.FontStyle]::Bold)
            $nameLabel.ForeColor = [System.Drawing.Color]::FromArgb(241, 242, 245)
            $nameLabel.BackColor = [System.Drawing.Color]::Transparent
            $nameLabel.Text = $accountName
            $badge = New-Object System.Windows.Forms.Label
            $badge.Location = [System.Drawing.Point]::new(($cardWidth - 88), 8)
            $badge.Size = [System.Drawing.Size]::new(76, 20)
            $badge.TextAlign = [System.Drawing.ContentAlignment]::MiddleCenter
            $badge.Font = [System.Drawing.Font]::new("Segoe UI", 8, [System.Drawing.FontStyle]::Bold)
            $badge.BackColor = [System.Drawing.Color]::FromArgb(56, 61, 72)
            $badge.ForeColor = [System.Drawing.Color]::FromArgb(190, 195, 205)
            if ($null -eq $Snapshot) {
                $badge.Text = "状态未知"
                $badge.BackColor = [System.Drawing.Color]::FromArgb(62, 49, 30)
                $badge.ForeColor = [System.Drawing.Color]::FromArgb(245, 158, 11)
            } elseif ($account.connected) {
                $badge.Text = "在线"
                $badge.BackColor = [System.Drawing.Color]::FromArgb(28, 67, 49)
                $badge.ForeColor = [System.Drawing.Color]::FromArgb(74, 222, 128)
            } else {
                $badge.Text = "离线"
                $badge.BackColor = [System.Drawing.Color]::FromArgb(62, 38, 42)
                $badge.ForeColor = [System.Drawing.Color]::FromArgb(248, 113, 113)
            }
            $metaLabel = New-Object System.Windows.Forms.Label
            $metaLabel.Location = [System.Drawing.Point]::new(12, 31)
            $metaLabel.Size = [System.Drawing.Size]::new(($cardWidth - 24), 15)
            $metaLabel.Font = [System.Drawing.Font]::new("Segoe UI", 8)
            $metaLabel.ForeColor = [System.Drawing.Color]::FromArgb(167, 144, 255)
            $metaLabel.BackColor = [System.Drawing.Color]::Transparent
            $tags = @()
            if ($account.primary) { $tags += "主账号" }
            if ($Snapshot -and $Snapshot.control -and $Snapshot.control.holder -eq $accountName) { $tags += "当前控制者" }
            if ($tags.Count -eq 0) { $tags += "Muse 设备" }
            $metaLabel.Text = $tags -join "  ·  "
            $recentLabel = New-Object System.Windows.Forms.Label
            $recentLabel.Location = [System.Drawing.Point]::new(12, 51)
            $recentLabel.Size = [System.Drawing.Size]::new(($cardWidth - 24), 16)
            $recentLabel.Font = [System.Drawing.Font]::new("Segoe UI", 7.8)
            $recentLabel.ForeColor = [System.Drawing.Color]::FromArgb(142, 149, 163)
            $recentLabel.BackColor = [System.Drawing.Color]::Transparent
            $recent = @($account.recent_commands)
            if ($null -ne $Snapshot -and $recent.Count -gt 0) {
                $last = $recent[0]
                $command = [string]$last.command
                if ($command.Length -gt 28) { $command = $command.Substring(0, 27) + "…" }
                $outcome = if ($last.ok) { "成功" } else { "失败" }
                $recentLabel.Text = "最近：$command  ·  $outcome  ·  $($last.duration_ms) ms"
                if (-not $last.ok -and $last.error) { $recentLabel.Text += "  ·  $($last.error)" }
            } elseif ($null -eq $Snapshot) {
                $recentLabel.Text = "最近命令：等待状态同步"
            } else {
                $recentLabel.Text = "最近命令：暂无"
            }
            [void]$accountCard.Controls.Add($nameLabel)
            [void]$accountCard.Controls.Add($badge)
            [void]$accountCard.Controls.Add($metaLabel)
            [void]$accountCard.Controls.Add($recentLabel)
            [void]$accountPanel.Controls.Add($accountCard)
        }
        $accountPanel.ResumeLayout()
    }.GetNewClosure()

    $lastSignature = ""
    $refresh = {
        $snapshot = Get-ControlSnapshot
        $names = @(Get-PairedAccountNames)
        $running = Test-Running
        $task = Get-AutostartTask
        $visibleCount = $names.Count
        if ($null -ne $snapshot -and @($snapshot.accounts).Count -gt 0) { $visibleCount = @($snapshot.accounts).Count }
        if ($running) {
            $daemonLabel.Text = "守护进程运行中"
            $statusDot.BackColor = [System.Drawing.Color]::FromArgb(34, 197, 94)
        } else {
            $daemonLabel.Text = "守护进程已停止"
            $statusDot.BackColor = [System.Drawing.Color]::FromArgb(245, 158, 11)
        }
        $autostartText = if ($task) { "开机自启已安装" } else { "开机自启未安装" }
        $updatedAt = if ($null -ne $snapshot -and $snapshot.updated_at) { [DateTimeOffset]::FromUnixTimeSeconds([long]$snapshot.updated_at).ToLocalTime().ToString("HH:mm:ss") } else { "" }
        $stateText = if ($null -eq $snapshot -and $running) { "等待首个状态快照" } elseif ($null -eq $snapshot) { "状态快照不可用" } else { "更新于 $updatedAt" }
        $statusDetails.Text = "$visibleCount 个配对账号  ·  $autostartText  ·  $stateText"
        $accountCountLabel.Text = if ($visibleCount -eq 1) { "1 个账号" } else { "$visibleCount 个账号" }
        if ($null -eq $snapshot) {
            $controllerValue.Text = if ($running) { "等待首个状态快照" } else { "守护进程未运行" }
        } elseif ($snapshot.control -and $snapshot.control.holder) {
            $controllerValue.Text = "$($snapshot.control.holder)  ·  剩余 $($snapshot.control.left_s) 秒"
        } else {
            $controllerValue.Text = "暂无账号控制鼠标和键盘"
        }
        $statusDot.Invalidate()
        $parts = @("snapshot=$([bool]($null -ne $snapshot))", "names=$($names -join ',')")
        if ($snapshot) {
            foreach ($account in @($snapshot.accounts)) {
                $recent = @($account.recent_commands)
                $lastCommand = if ($recent.Count -gt 0) { [string]$recent[0].command } else { "" }
                $lastOk = if ($recent.Count -gt 0) { [string]$recent[0].ok } else { "" }
                $lastDuration = if ($recent.Count -gt 0) { [string]$recent[0].duration_ms } else { "" }
                $parts += "$($account.name)|$($account.connected)|$($account.primary)|$lastCommand|$lastOk|$lastDuration"
            }
            if ($snapshot.control) { $parts += "controller=$($snapshot.control.holder)" }
        }
        $signature = [string]::Join(";", [string[]]$parts)
        if ($signature -ne $lastSignature) {
            $lastSignature = $signature
            & $renderAccounts $snapshot $names
        }
        $primaryButton.Text = if ($running) { "停止守护进程" } else { "启动守护进程" }
    }.GetNewClosure()

    $primaryButton.add_Click({ Switch-Daemon; & $refresh }.GetNewClosure())
    $menuButton.add_Click({
        $arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" menu"
        Start-Process powershell.exe -ArgumentList $arguments -WorkingDirectory $Here
    }.GetNewClosure())
    $logsButton.add_Click({ if (Test-Path $LogFile) { Start-Process notepad.exe -ArgumentList "`"$LogFile`"" } }.GetNewClosure())

    $openDashboard = {
        & $refresh
        $screen = [System.Windows.Forms.Screen]::FromPoint([System.Windows.Forms.Cursor]::Position)
        $area = $screen.WorkingArea
        $form.Location = [System.Drawing.Point]::new(
            [Math]::Max($area.Left + 8, $area.Right - $form.Width - 14),
            [Math]::Max($area.Top + 8, $area.Bottom - $form.Height - 14))
        if (-not $form.Visible) { $form.Show() }
        $form.Activate()
        $form.BringToFront()
    }.GetNewClosure()
    $icon.add_MouseClick({
        param($sender, $e)
        if ($e.Button -eq [System.Windows.Forms.MouseButtons]::Left) { & $openDashboard }
    }.GetNewClosure())
    $form.add_Deactivate({ if ($form.Visible) { $form.Hide() } }.GetNewClosure())

    $refreshTimer = New-Object System.Windows.Forms.Timer
    $refreshTimer.Interval = 2500
    $refreshTimer.add_Tick({ if ($form.Visible) { & $refresh } }.GetNewClosure())
    $refreshTimer.Start()

    $menu.add_Opening({
        $menu.Items.Clear()
        $openPanel = [System.Windows.Forms.ToolStripMenuItem]::new("打开 Muse 状态面板")
        $openPanel.add_Click({ & $openDashboard }.GetNewClosure())
        [void]$menu.Items.Add($openPanel)
        [void]$menu.Items.Add((New-Object System.Windows.Forms.ToolStripSeparator))
        $snapshot = Get-ControlSnapshot
        if ($null -eq $snapshot) {
            $stale = [System.Windows.Forms.ToolStripMenuItem]::new("离线或状态快照已过期")
            $stale.Enabled = $false
            [void]$menu.Items.Add($stale)
            foreach ($view in @(Get-AccountView)) {
                $unknown = [System.Windows.Forms.ToolStripMenuItem]::new("$(Format-AccountShort $view) · 状态未知")
                $unknown.Enabled = $false
                [void]$menu.Items.Add($unknown)
            }
        } else {
            foreach ($account in @($snapshot.accounts)) {
                $flags = @()
                if ($account.connected) { $flags += "在线" } else { $flags += "离线" }
                if ($account.primary) { $flags += "主账号" }
                if ($snapshot.control -and $snapshot.control.holder -eq $account.name) { $flags += "控制中" }
                $entry = [System.Windows.Forms.ToolStripMenuItem]::new("$(Format-AccountShort $account) · $($flags -join ' · ')")
                $entry.Enabled = $false
                [void]$menu.Items.Add($entry)
                $recent = @($account.recent_commands)
                if ($recent.Count -gt 0) {
                    $last = $recent[0]
                    $outcome = if ($last.ok) { "成功" } else { "失败" }
                    $why = if (-not $last.ok -and $last.error) { " · $($last.error)" } else { "" }
                    $item = [System.Windows.Forms.ToolStripMenuItem]::new("最近：$($last.command) · $outcome · $($last.duration_ms) ms$why")
                    $item.Enabled = $false
                    [void]$menu.Items.Add($item)
                } else {
                    $item = [System.Windows.Forms.ToolStripMenuItem]::new("最近命令：暂无")
                    $item.Enabled = $false
                    [void]$menu.Items.Add($item)
                }
            }
            if ($snapshot.control -and $snapshot.control.holder) {
                $controller = [System.Windows.Forms.ToolStripMenuItem]::new("鼠标键盘控制者：$($snapshot.control.holder)（$($snapshot.control.left_s) 秒）")
                $controller.Enabled = $false
                [void]$menu.Items.Add($controller)
            }
        }
        [void]$menu.Items.Add((New-Object System.Windows.Forms.ToolStripSeparator))
        $toggle = [System.Windows.Forms.ToolStripMenuItem]::new($(if (Test-Running) { "停止守护进程" } else { "启动守护进程" }))
        $toggle.add_Click({ Switch-Daemon }.GetNewClosure())
        [void]$menu.Items.Add($toggle)
        [void]$menu.Items.Add((New-Object System.Windows.Forms.ToolStripSeparator))
        $exit = [System.Windows.Forms.ToolStripMenuItem]::new("退出托盘")
        $exit.add_Click({ $icon.Visible = $false; $form.Close() }.GetNewClosure())
        [void]$menu.Items.Add($exit)
    }.GetNewClosure())
    $form.add_FormClosed({
        $refreshTimer.Stop()
        $refreshTimer.Dispose()
        $icon.Visible = $false
        $icon.Dispose()
        $menu.Dispose()
        $logoBitmap.Dispose()
        if ($ownsTrayIcon) { $trayIcon.Dispose() }
    }.GetNewClosure())
    [System.Windows.Forms.Application]::Run($form)
}

# Two daemons with one identity fight over the session: stop any running one.
function Stop-Daemons {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Get-Daemons | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}

function Start-Daemon {
    $task = Get-AutostartTask
    $elevated = $task -and $task.Principal.RunLevel -eq "Highest"
    if (Test-Running) {
        Write-Host "守护进程已经在运行。" -ForegroundColor Yellow
        return
    }
    if ($elevated -and -not (Request-Admin "daemon-start" -Hidden)) { return }
    if (-not (Install-Deps)) { return }
    if ($task) {
        Start-ScheduledTask -TaskName $TaskName
    } else {
        $python = (Get-Command python.exe).Source
        $pythonw = Join-Path (Split-Path -Parent $python) "pythonw.exe"
        if (-not (Test-Path $pythonw)) { $pythonw = $python }
        Start-Process $pythonw -WorkingDirectory $Here -WindowStyle Hidden -ArgumentList @(
            "`"$(Join-Path $Here "windaemon.py")`"", "--no-token-prompt")
    }
    Write-Host "已在后台启动，几秒后上线。" -ForegroundColor Green
}

function Stop-Daemon {
    if (-not (Test-Running)) {
        Write-Host "守护进程当前未运行。" -ForegroundColor Yellow
        return
    }
    $task = Get-AutostartTask
    if ($task -and $task.Principal.RunLevel -eq "Highest" -and -not (Test-Admin)) {
        if (-not (Request-Admin "daemon-stop" -Hidden)) { return }
    }
    Stop-Daemons
    Start-Sleep -Seconds 1
    if ((Test-Running) -and -not (Test-Admin)) {
        [void](Request-Admin "daemon-stop" -Hidden)
        return
    }
    if (Test-Running) { Write-Host "守护进程仍在运行；可能需要管理员权限。" -ForegroundColor Red }
    else { Write-Host "守护进程已停止。" -ForegroundColor Green }
}

# Menu 9 is a toggle, while the GUI calls explicit start/stop actions.
function Switch-Daemon {
    if (Test-Running) { Stop-Daemon } else { Start-Daemon }
}

function Install-Deps {
    if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
        Write-Host "没找到 Python。去 python.org 装 3.10 以上，安装时勾选 Add python.exe to PATH。" -ForegroundColor Red
        return $false
    }
    python -c "import usb, libusb_package, cryptography, websockets, comtypes, mss, PIL, numpy, python_socks" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "正在安装依赖..."
        python -m pip install --no-warn-script-location --disable-pip-version-check -r (Join-Path $Here "requirements.txt")
        if ($LASTEXITCODE -ne 0) {
            Write-Host "依赖安装失败，看上面的报错。" -ForegroundColor Red
            return $false
        }
    }
    return $true
}

function Invoke-Autostart([switch]$Admin) {
    if (-not (Install-Deps)) { return }
    Stop-Daemons
    $script = Join-Path $Here "install-autostart.ps1"
    if ($Admin) { & $script -Admin -StartNow } else { & $script -StartNow }
}

function Remove-Autostart {
    # An admin-mode task (RunLevel Highest) can only be stopped/unregistered elevated.
    $task = Get-AutostartTask
    if ($task -and $task.Principal.RunLevel -eq "Highest" -and -not (Test-Admin)) {
        if (-not (Request-Admin "autostart-remove" -Hidden)) {
            if (-not $script:AdminCancelled) { Write-Host "已在管理员权限下卸载开机自启，几秒后生效。" -ForegroundColor Green }
            return
        }
    }
    # Only the autostart goes: a daemon started by hand keeps running (as before 0.2.18).
    & (Join-Path $Here "uninstall-autostart.ps1")
}

# 远程桌面（RDP）会话一断开，桌面就不再绘制：截图全黑、输入无效。
# tscon 把当前会话转给本机控制台：远程窗口断开，桌面继续运行。需要管理员。
function Connect-Console([switch]$Confirmed) {
    $sid = (Get-Process -Id $PID).SessionId
    $name = [string]$env:SESSIONNAME
    if ($name -like "Console*") {
        Write-Host "当前就是本机控制台会话，不是系统远程桌面，不需要这一步。" -ForegroundColor Green
        return
    }
    Write-Host "当前会话：$name（编号 $sid）"
    Write-Host "这会断开你的远程桌面窗口，但桌面继续运行，Muse 仍能截图和操作。"
    Write-Host "之后要再看桌面，重新用远程桌面连上即可（会要求输入密码）。"
    Write-Host "注意：转到控制台后分辨率可能变成显卡默认值。"
    if (-not $Confirmed -and (Read-Host "确定要断开吗？输入 y 回车").Trim() -ne "y") { Write-Host "已取消。"; return }
    $tscon = Join-Path $env:SystemRoot "System32\tscon.exe"
    if (-not (Test-Path $tscon)) {
        Write-Host "这台电脑没有 tscon（家庭版没有远程桌面主机功能）。" -ForegroundColor Red
        return
    }
    & $tscon $sid /dest:console
    if ($LASTEXITCODE -ne 0) { Write-Host "tscon 失败（代码 $LASTEXITCODE），需要以管理员运行。" -ForegroundColor Red }
}

# Only the names Muse shows (device.json); the computer's own name is not touched.
function Set-DeviceNames {
    $file = Join-Path $StateDir "device.json"
    $now = @{}
    if (Test-Path $file) {
        try { (Get-Content -LiteralPath $file -Raw -Encoding UTF8 | ConvertFrom-Json).PSObject.Properties |
              ForEach-Object { $now[$_.Name] = [string]$_.Value } } catch {}
    }
    Write-Host "只改 Muse 里显示的名字，不改电脑系统的名字。直接回车 = 不变，输入 - = 恢复默认。"
    $fields = @(
        @("display_name", "显示名称（中文可以，最多 64 字）", $env:COMPUTERNAME, '^[^\x00-\x1f]{1,64}$'),
        @("model_id", "型号 ID（小写字母、数字、-）", "muse-gadget-windows", '^[a-z0-9-]{1,64}$'),
        @("model_name", "型号名称（只能英文，不能有引号和反斜杠）", "Windows PC", '^[ !#-\[\]-~]{1,128}$'))
    foreach ($f in $fields) {
        $shown = if ($now[$f[0]]) { $now[$f[0]] } else { "$($f[2])（默认）" }
        $v = (Read-Host "$($f[1])，现在是 $shown").Trim()
        if ($v -eq "-") { $now.Remove($f[0]) }
        elseif ($v) {
            if ($v -cnotmatch $f[3]) { Write-Host "格式不对，没保存。" -ForegroundColor Red; return }
            $now[$f[0]] = $v
        }
    }
    New-Item -ItemType Directory -Force -Path $StateDir | Out-Null
    [IO.File]::WriteAllText($file, ($now | ConvertTo-Json -Compress), (New-Object Text.UTF8Encoding $false))
    $hint = if (Test-Running) { "选 9 停止再选 9 开启后生效。" } else { "下次启动生效。" }
    Write-Host "已保存。$hint" -ForegroundColor Green
}

function Set-NetworkRoute {
    $proxyFile = [IO.Path]::Combine($Here, "proxy.txt")   # may not exist yet
    $relayFile = [IO.Path]::Combine($Here, "relay.txt")
    $proxyNow = if (Test-Path $proxyFile) { ((Get-Content -LiteralPath $proxyFile -Encoding UTF8 | Where-Object { $_.Trim() -and -not $_.Trim().StartsWith("#") }) -join "，") } else { "" }
    $relayNow = if (Test-Path $relayFile) { ((Get-Content -LiteralPath $relayFile -Encoding UTF8 | Where-Object { $_.Trim() -and -not $_.Trim().StartsWith("#") } | Select-Object -First 1)) } else { "" }
    Write-Host ("  代理：" + $(if ($proxyNow) { $proxyNow } else { "（没设）" }))
    Write-Host ("  中转：" + $(if ($relayNow) { $relayNow } else { "（没设，直连官方）" }))
    Write-Host ""
    Write-Host "  1  填中转域名（自备的 Cloudflare Worker，国内可代替代理）"
    Write-Host "  2  填代理"
    $which = (Read-Host "选 1 或 2 后回车（直接回车 = 取消）").Trim()
    $utf8 = New-Object Text.UTF8Encoding $false
    if ($which -eq "1") {
        Write-Host "只填域名，例如 relay.example.com（可带 :端口），不要 https://。部署代码在程序目录 relay-worker 文件夹，或图形界面「中转」页的「部署说明与代码」。"
        $text = (Read-Host "中转域名（直接回车 = 不变，输入 - = 删除、直连官方）").Trim()
        if (-not $text) { Write-Host "没有改。"; return }
        if ($text -eq "-") {
            Remove-Item -LiteralPath $relayFile -Force -ErrorAction SilentlyContinue
            Write-Host "已删除中转，改回直连官方。" -ForegroundColor Green
        } else {
            $checked = $text | python -c "import sys; from musegadget import server_hosts as s`ntry: print(s.normalize_relay(sys.stdin.read().strip()))`nexcept s.RelayError as e: print(e); sys.exit(2)"
            if ($LASTEXITCODE -ne 0) { Write-Host "没保存：$checked" -ForegroundColor Red; return }
            [IO.File]::WriteAllText($relayFile, "$checked`r`n", $utf8)
            Write-Host "已保存中转：$checked" -ForegroundColor Green
        }
    } elseif ($which -eq "2") {
        Write-Host "格式 http://地址:端口 或 socks5://用户名:密码@地址:端口。多条请直接编辑同目录 proxy.txt（一行一条，自动选最快）。"
        $text = (Read-Host "代理（直接回车 = 不变，输入 - = 删除）").Trim()
        if (-not $text) { Write-Host "没有改。"; return }
        if ($text -eq "-") {
            Remove-Item -LiteralPath $proxyFile -Force -ErrorAction SilentlyContinue
            Write-Host "已删除代理。" -ForegroundColor Green
        } elseif ($text -notmatch '^(http|https|socks5h?)://\S+$') {
            Write-Host "没保存：要以 http://、https:// 或 socks5:// 开头。" -ForegroundColor Red; return
        } else {
            [IO.File]::WriteAllText($proxyFile, "$text`r`n", $utf8)
            Write-Host "已保存代理。" -ForegroundColor Green
        }
    } else { Write-Host "已取消。"; return }
    $hint = if (Test-Running) { "选 9 停止再选 9 开启后生效。" } else { "下次启动生效；配对（选 1 或 2）也会用它。" }
    Write-Host $hint
}

# 添加账号时的新名字：导入只在添加账号时做，绝不落到已有账号上。没有账号时直接用 main。
function Select-NewAccount {
    $views = @(Get-AccountView)
    if ($views.Count -eq 0 -and -not (Test-Path (Join-Path $StateDir "sdk_token"))) { return "main" }
    $suggested = "dev1"
    try { $suggested = ((& python -m musegadget.transfer suggest-name 2>$null | Select-Object -Last 1) | ConvertFrom-Json).name } catch {}
    $n = (Read-Host "新账号的名字（字母、数字、- 或 _，直接回车用 $suggested）").Trim()
    if (-not $n) { $n = $suggested }
    if ($n -notmatch '^[A-Za-z0-9_-]{1,32}$' -or $n -eq "main") { Write-Host "名字不合规。"; return "" }
    $dir = Join-Path (Join-Path $StateDir "accounts") $n
    # 只认 pairing.json：已配对的不覆盖；只有令牌、还没配对完的账号可以接着配对或导入。
    if (Test-Path (Join-Path $dir "pairing.json")) {
        Write-Host "已经有叫 $n 的账号了。要改它的令牌或配对，选 3 管理账号。" -ForegroundColor Yellow
        return ""
    }
    if (Test-Path (Join-Path $dir "sdk_token")) { Write-Host "账号 $n 还没配对完（只有 SDK token），接着配对或导入。" }
    return $n
}

# 选一个已有账号（有配对或只存了令牌）；只有一个时直接选它。
function Select-ExistingAccount([string]$Prompt = "选哪个账号") {
    $views = @(Get-AccountView -All)
    if ($views.Count -eq 0) { Write-Host "还没有账号（先选 2 添加）。"; return "" }
    if ($views.Count -eq 1) { return $views[0].name }
    for ($i = 0; $i -lt $views.Count; $i++) { Write-Host ("  {0}  {1}" -f ($i + 1), (Format-Account $views[$i])) }
    $k = 0
    if ([int]::TryParse((Read-Host "$Prompt？输入数字后回车").Trim(), [ref]$k) -and $k -ge 1 -and $k -le $views.Count) { return $views[$k - 1].name }
    Write-Host "已取消。"
    return ""
}

# 粘贴的凭据导入后不留在剪贴板：剪贴板里还是这段内容（空白、换行不算）才清掉，别的内容不动。
# 和 musegadget.transfer.clear_clipboard_if 同一规则。只清当前剪贴板；Win+V 历史和云同步里的副本要自己删。
# 清掉了返回 $true。
function Clear-ClipboardCredential([string]$Text) {
    $want = ([string]$Text) -replace '[\s\uFEFF]', ''
    if (-not $want) { return $false }
    $held = ""
    try { $held = [string](Get-Clipboard -Raw -ErrorAction Stop) } catch { return $false }
    $same = $held -and ((($held -replace '[\s\uFEFF]', '')) -ceq $want)
    $held = ""; $want = ""
    if (-not $same) { return $false }
    try { Set-Clipboard -Value $null -ErrorAction Stop; return $true } catch {
        try { cmd /c "echo off | clip"; return $true } catch { return $false }
    }
}

function Get-ImportErrorText([string]$Text) {
    if ($Text -like "*already exists*") { return "已经有这个名字的账号了。添加不会覆盖已有账号；要改它的令牌或配对，选 3 管理账号。" }
    if ($Text -like "*already paired*") { return "这个账号已经配了另一个 Muse 设备记录。确实要换，选 3 管理账号 › 替换配对。" }
    if ($Text -like "*not an SDK token*") { return "这是配对文件，不是 SDK token。" }
    if ($Text -like "*not a pairing file*") { return "这是 SDK token，不是配对文件。" }
    if ($Text -like "*newer tokens*") { return "这台电脑上这份配对的令牌比要导入的更新（令牌会轮换），没有用旧的覆盖。" }
    if ($Text -like "*not a pairing*") { return "内容不是 pairing.json 也不是 SDK token，检查是否复制完整。" }
    if ($Text -like "*cannot read*") { return "读不了这个文件。" }
    return "导入失败：$Text"
}

# python -m musegadget.transfer 的结果：最后一行 JSON。
function Invoke-TransferImport([string]$Account, [string[]]$Files, [switch]$Force, [string]$Expect = "", [switch]$Replace) {
    $arguments = @("-m", "musegadget.transfer", "--account", $Account, "import")
    if ($Force) { $arguments += "--force" }
    if ($Expect) { $arguments += @("--expect", $Expect) }
    if ($Replace) { $arguments += "--replace" }
    $lines = @(& python @arguments @Files 2>&1 | ForEach-Object { "$_" })
    $last = @($lines | Where-Object { $_.Trim().StartsWith("{") } | Select-Object -Last 1)
    if ($last.Count -eq 0) { return $null }
    try { return ($last[0] | ConvertFrom-Json) } catch { return $null }
}

# 添加新账号：python -m musegadget.transfer add（多个文件时 add_many）。已有这个名字的账号就拒绝，
# 什么都没导入时删掉刚建的文件夹，第一个配对的账号记为主账号。每个文件一行结果（file、imported 或 error）。
function Invoke-TransferAdd([string]$Account, [string[]]$Files) {
    $arguments = @("-m", "musegadget.transfer", "--account", $Account, "add")
    foreach ($f in $Files) { $arguments += @("--file", $f) }
    $lines = @(& python @arguments 2>&1 | ForEach-Object { "$_" })
    $last = @($lines | Where-Object { $_.Trim().StartsWith("{") } | Select-Object -Last 1)
    if ($last.Count -eq 0) { return $null }
    try { $result = $last[0] | ConvertFrom-Json } catch { return $null }
    if ($null -ne $result.results) { return @($result.results) }
    return @([pscustomobject]@{ file = $Files[0]; imported = $result.imported; error = $result.error })
}

# 守护进程在运行就重启（新导入的账号随之上线）；自启任务是管理员权限时在管理员窗口里重启。
function Restart-Daemon {
    $task = Get-AutostartTask
    if ($task -and $task.Principal.RunLevel -eq "Highest" -and -not (Test-Admin)) {
        if (-not (Request-Admin "daemon-restart" -Hidden)) {
            if (-not $script:AdminCancelled) { Write-Host "已在管理员权限下重启守护进程，几秒后上线。" -ForegroundColor Green }
            return
        }
    }
    Stop-Daemons
    Start-Sleep -Seconds 1
    if ((Test-Running) -and -not (Test-Admin)) {
        if (-not (Request-Admin "daemon-restart" -Hidden) -and -not $script:AdminCancelled) {
            Write-Host "已在管理员权限下重启守护进程，几秒后上线。" -ForegroundColor Green
        }
        return
    }
    Start-Daemon
}

# 导入另一台电脑或手机导出的 pairing.json 和 SDK token：直接粘贴内容，或给文件路径。
# 添加账号：读取剪贴板、粘贴、文件导入，或蓝牙配对。导入只在这里，绝不覆盖已有账号。
function Add-Account {
    if (-not (Install-Deps)) { return }
    $account = Select-NewAccount
    if (-not $account) { return }
    Write-Host ""
    Write-Host "  1  读取剪贴板（另一台设备导出的 pairing.json 和 / 或 SDK token，已经复制好时最方便）"
    Write-Host "  2  粘贴内容"
    Write-Host "  3  输入文件路径"
    Write-Host "  4  蓝牙配对（要这个账号的 SDK token）"
    $how = (Read-Host "怎么添加？直接回车 = 读取剪贴板").Trim()
    if ($how -eq "4") { Invoke-BluetoothPair $account; return }
    if (-not $how) { $how = "1" }
    # 1 剪贴板 → 3（下面的旧编号）；2 粘贴 → 1；3 文件 → 2
    $how = @{ "1" = "3"; "2" = "1"; "3" = "2" }[$how]
    if (-not $how) { Write-Host "已取消。"; return }
    Import-Into $account $how
}

function Invoke-BluetoothPair([string]$Account) {
    Write-Host ""
    Write-Host "手机 Muse App - 添加设备 - 点 MuseGadget-XXXXXX。要求确认时在这个窗口按回车；SDK token 填这个账号的。"
    Write-Host "国内直连不通时，先选 14 填中转域名（或代理），再来配对。"
    if ($Account -eq "main") { python winpair.py --random-addr } else { python winpair.py --random-addr --account $Account }
    if ($LASTEXITCODE -eq 0) { Write-Host "`n配对成功。" -ForegroundColor Green; if (Test-Running) { Restart-Daemon } }
    else { Write-Host "`n配对失败，把上面的输出或 $(Join-Path $StateDir 'winpair.log') 发给我。" -ForegroundColor Red }
}

# 把粘贴 / 文件 / 剪贴板的内容导入到新账号 $account（$how：1 粘贴，2 文件，3 剪贴板）。
function Import-Into([string]$account, [string]$how) {
    $files = @()
    $pastedText = ""
    $tmp = Join-Path $StateDir ".paste-import"
    if ($how -eq "2") {
        Write-Host "输入文件路径，一行一个（可以在资源管理器里按住 Shift 右键 › 复制为路径），输完直接回车："
        while ($true) {
            $path = (Read-Host "文件").Trim().Trim('"').Trim("'")
            if (-not $path) { break }
            if (Test-Path -LiteralPath $path -PathType Leaf) { $files += $path } else { Write-Host "  找不到：$path" -ForegroundColor Yellow }
        }
    } else {
        $buffer = New-Object Text.StringBuilder
        if ($how -eq "3") {
            try { foreach ($line in @(Get-Clipboard)) { [void]$buffer.AppendLine([string]$line) } } catch {}
        } else {
            Write-Host "粘贴 pairing.json 的全部内容和 / 或 SDK token（右键或 Ctrl+V），粘完在新的一行输入 END 回车："
            while ($true) {
                $line = Read-Host
                if ($null -eq $line -or $line.Trim() -eq "END") { break }
                [void]$buffer.AppendLine($line)
            }
        }
        $text = $buffer.ToString()
        $pastedText = $text      # 导入成功后，剪贴板里还是它才清掉
        [void]$buffer.Clear()
        # 第一个 { 到最后一个 } 是 pairing.json；它外面 mgst_ 开头的是 SDK token。
        $json = ""; $outside = $text
        $open = $text.IndexOf("{"); $close = $text.LastIndexOf("}")
        if ($open -ge 0 -and $close -gt $open) {
            $json = $text.Substring($open, $close - $open + 1)
            $outside = $text.Substring(0, $open) + "`n" + $text.Substring($close + 1)
        }
        $tokens = @([regex]::Matches($outside, '(?<![A-Za-z0-9_-])mgst_[A-Za-z0-9_-]+') | ForEach-Object { $_.Value } | Select-Object -Unique)
        $text = ""; $outside = ""
        $valid = @($tokens | Where-Object { $_ -cmatch '^mgst_[A-Za-z0-9_-]{43}$' })
        if ($valid.Count -gt 1) { Write-Host "粘贴了不止一个 SDK token，一次只导入一个账号。" -ForegroundColor Red; return }
        if ($tokens.Count -gt 0 -and $valid.Count -eq 0) { Write-Host "SDK token 格式不对：应以 mgst_ 开头，共 48 位，检查是否复制完整。" -ForegroundColor Red; return }
        if (-not $json -and $valid.Count -eq 0) { Write-Host "没有找到可以导入的内容（pairing.json 从 { 到 }，或 mgst_ 开头的 SDK token）。" -ForegroundColor Red; return }
        # 只有自己能打开的临时文件夹；导入完马上删除。
        Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
        try {
            $security = New-Object Security.AccessControl.DirectorySecurity
            $security.SetAccessRuleProtection($true, $false)
            $me = [Security.Principal.WindowsIdentity]::GetCurrent().User
            $security.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($me, "FullControl", "ContainerInherit, ObjectInherit", "None", "Allow")))
            [void][IO.Directory]::CreateDirectory($tmp, $security)
        } catch { New-Item -ItemType Directory -Force -Path $tmp | Out-Null }
        $utf8 = New-Object Text.UTF8Encoding $false
        if ($json) { $f = Join-Path $tmp "pairing.json"; [IO.File]::WriteAllText($f, "$json`n", $utf8); $files += $f }
        if ($valid.Count -eq 1) { $f = Join-Path $tmp "sdk_token"; [IO.File]::WriteAllText($f, "$($valid[0])`n", $utf8); $files += $f }
        $json = ""; $tokens = @(); $valid = @()
    }
    if ($files.Count -eq 0) { Write-Host "没有可导入的内容。"; return }
    try {
        $rows = Invoke-TransferAdd $account $files
        if ($null -eq $rows) {
            $pastedText = ""
            if (-not (Test-Path (Join-Path $Here "musegadget\transfer.py"))) { Write-Host "程序目录里的文件不完整（缺少 musegadget\transfer.py），请用最新版本整个覆盖程序目录。" -ForegroundColor Red }
            else { Write-Host "导入失败：Python 没有给出结果。" -ForegroundColor Red }
            return
        }
    } finally {
        Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    }
    $pairingDone = @($rows | Where-Object { $_.imported -eq "pairing" }).Count -gt 0
    $tokenDone = @($rows | Where-Object { $_.imported -eq "token" }).Count -gt 0
    foreach ($r in @($rows | Where-Object { $_.error })) {
        Write-Host ("  " + [IO.Path]::GetFileName([string]$r.file) + "：" + (Get-ImportErrorText ([string]$r.error))) -ForegroundColor Red
    }
    if (-not $pairingDone -and -not $tokenDone) { $pastedText = ""; return }
    if ($pastedText -and (Clear-ClipboardCredential $pastedText)) { Write-Host "剪贴板里的凭据已清掉。" }
    $pastedText = ""
    if ($pairingDone) { Write-Host "已添加账号 $account。" -ForegroundColor Green }
    else { Write-Host "已保存账号 $account 的 SDK token。" -ForegroundColor Green }
    $dir = if ($account -eq "main") { $StateDir } else { Join-Path (Join-Path $StateDir "accounts") $account }
    if (-not (Test-Path (Join-Path $dir "pairing.json"))) {
        if ((Read-Host "现在用蓝牙配对它吗？[Y/n]").Trim() -notmatch '^[Nn]') { Invoke-BluetoothPair $account }
        return
    }
    if (-not (Test-Path (Join-Path $dir "sdk_token"))) { Write-Host "以后要重新配对时还需要 SDK token：选 3 管理账号 › 更换 SDK 令牌 保存它。" }
    Write-Host "导入后请在原来的设备上停用这个账号（同一份配对只能一台设备在线）。"
    if (Test-Running) {
        Write-Host "正在重启守护进程，让账号上线..."
        Restart-Daemon
    } elseif ((Read-Host "现在在后台启动守护进程，让账号上线吗？[Y/n]").Trim() -notmatch '^[Nn]') {
        Start-Daemon
    } else {
        Write-Host "之后选 9 后台启动，或选 10 安装开机自启。"
    }
}

# 导出配对，拿到另一台电脑或手机上导入，不用重新配对。
function Export-Pairing([string]$Given = "") {
    $views = @(Get-AccountView -All)
    if ($Given) { $views = @($views | Where-Object { $_.name -eq $Given }) }
    if ($views.Count -eq 0) { Write-Host "还没有账号。"; return }
    $pick = 0
    if ($views.Count -gt 1) {
        for ($i = 0; $i -lt $views.Count; $i++) { Write-Host ("  {0}  {1}" -f ($i + 1), (Format-Account $views[$i])) }
        $n = 0
        if (-not [int]::TryParse((Read-Host "导出哪个账号？输入数字后回车").Trim(), [ref]$n) -or $n -lt 1 -or $n -gt $views.Count) {
            Write-Host "已取消。"; return
        }
        $pick = $n - 1
    }
    $account = $views[$pick].name
    $out = Join-Path (Join-Path $StateDir "export") $account
    New-Item -ItemType Directory -Force -Path $out | Out-Null
    $null = python -m musegadget.transfer --account $account export --kind pairing --out (Join-Path $out "pairing.json") 2>&1
    $withPairing = $LASTEXITCODE -eq 0
    $null = python -m musegadget.transfer --account $account export --kind token --out (Join-Path $out "sdk_token") 2>&1
    $withToken = $LASTEXITCODE -eq 0
    if (-not $withPairing -and -not $withToken) { Write-Host "这个账号没有有效的配对，也没有保存 SDK token，导出失败。" -ForegroundColor Red; return }
    Write-Host "已导出到：$out" -ForegroundColor Green
    if (-not $withPairing) { Write-Host "  只有 sdk_token（这个账号还没有配对；到新设备上用它蓝牙配对）" }
    else { Write-Host ("  pairing.json" + $(if ($withToken) { " 和 sdk_token" } else { "" })) }
    Write-Host "里面是这个账号的登录凭据，像密码一样保管，导入新设备后把这个文件夹删掉。"
    Start-Process explorer.exe $out
    if ($withPairing -and (Read-Host "要在新设备上用的话，现在就在这台电脑忘记 $account 的配对吗（同一份配对不能两边同时在线）？[y/N]").Trim() -match '^[Yy]') {
        $null = python -m musegadget.transfer --account $account forget 2>&1
        if ($LASTEXITCODE -eq 0) { Write-Host "已在这台电脑忘记 $account。" -ForegroundColor Green; if (Test-Running) { Restart-Daemon } }
    }
}

# 读一段粘贴的内容，粘完在新的一行输入 END 回车。
function Read-Pasted([string]$Prompt) {
    Write-Host $Prompt
    $buffer = New-Object Text.StringBuilder
    while ($true) {
        $line = Read-Host
        if ($null -eq $line -or $line.Trim() -eq "END") { break }
        [void]$buffer.AppendLine($line)
    }
    return $buffer.ToString().Trim()
}

# 写一个只有自己能读的临时文件，交给 transfer；调用方负责删除。
function Write-TempCredential([string]$Text) {
    $f = Join-Path $StateDir (".import-" + [guid]::NewGuid().ToString("N"))
    [IO.File]::WriteAllText($f, "$Text`n", (New-Object Text.UTF8Encoding $false))
    return $f
}

# 管理一个已有账号：只做维护（换令牌、重新配对、替换配对、导出、忘记、删除），不在这里导入新账号。
function Manage-Account {
    if (-not (Install-Deps)) { return }
    $account = Select-ExistingAccount "管理哪个账号"
    if (-not $account) { return }
    Write-Host ""
    Write-Host "账号 $account："
    Write-Host "  1  更换 SDK 令牌"
    Write-Host "  2  重新蓝牙配对"
    Write-Host "  3  替换配对（用另一台设备导出的 pairing.json）"
    Write-Host "  4  导出（搬到别的设备）"
    Write-Host "  5  忘记配对（保留令牌，之后可重新配对）"
    Write-Host "  6  删除这个账号"
    switch ((Read-Host "选哪个").Trim()) {
        "1" {
            $text = Read-Pasted "粘贴 SDK token（mgst_ 开头），在新的一行输入 END 回车："
            if (-not $text) { Write-Host "没有内容。"; return }
            $f = Write-TempCredential $text
            try { $r = Invoke-TransferImport $account @($f) -Expect token } finally { Remove-Item -LiteralPath $f -Force -ErrorAction SilentlyContinue }
            if ($r -and -not $r.error) {
                Write-Host "已更换 $account 的 SDK token。" -ForegroundColor Green
                if (Clear-ClipboardCredential $text) { Write-Host "剪贴板里的凭据已清掉。" }
            }
            else { Write-Host (Get-ImportErrorText ([string]$(if ($r) { $r.error } else { "Python 没有给出结果" }))) -ForegroundColor Red }
            $text = ""
        }
        "2" { Invoke-BluetoothPair $account }
        "3" {
            if ((Read-Host "替换会断开 $account，并用新的配对覆盖它现在的配对（令牌保留）。继续吗？[y/N]").Trim() -notmatch '^[Yy]') { Write-Host "已取消。"; return }
            $how = (Read-Host "  1  粘贴内容   2  输入文件路径   ").Trim()
            $f = ""; $temp = $false
            if ($how -eq "2") {
                $f = (Read-Host "文件").Trim().Trim('"').Trim("'")
                if (-not (Test-Path -LiteralPath $f -PathType Leaf)) { Write-Host "找不到：$f"; return }
            } else {
                $text = Read-Pasted "粘贴 pairing.json 的全部内容，粘完在新的一行输入 END 回车："
                if (-not $text) { Write-Host "没有内容。"; return }
                $f = Write-TempCredential $text; $temp = $true
            }
            try {
                $r = Invoke-TransferImport $account @($f) -Expect pairing -Replace
                $row = if ($r) { @($r.results)[0] } else { $null }
                if ($row -and $row.error -like "*newer tokens*" -and
                    (Read-Host "这台电脑上这份配对的令牌更新（旧令牌可能已作废）。仍用文件里的覆盖吗？[y/N]").Trim() -match '^[Yy]') {
                    $r = Invoke-TransferImport $account @($f) -Expect pairing -Replace -Force
                    $row = if ($r) { @($r.results)[0] } else { $null }
                }
            } finally { if ($temp) { Remove-Item -LiteralPath $f -Force -ErrorAction SilentlyContinue } }
            if ($row -and $row.imported -eq "pairing") {
                Write-Host "已替换 $account 的配对。" -ForegroundColor Green
                if ($temp -and (Clear-ClipboardCredential $text)) { Write-Host "剪贴板里的凭据已清掉。" }
                $text = ""
                if (Test-Running) { Restart-Daemon }
            } else {
                $text = ""
                Write-Host (Get-ImportErrorText ([string]$(if ($row) { $row.error } else { "Python 没有给出结果" }))) -ForegroundColor Red
            }
        }
        "4" { Export-Pairing $account }
        "5" {
            if ((Read-Host "忘记 $account 的配对？Muse 云端的设备记录不受影响。[y/N]").Trim() -notmatch '^[Yy]') { Write-Host "已取消。"; return }
            $null = python -m musegadget.transfer --account $account forget 2>&1
            if ($LASTEXITCODE -eq 0) { Write-Host "已忘记，可以重新配对。" -ForegroundColor Green; if (Test-Running) { Restart-Daemon } }
            else { Write-Host "没能忘记这个配对。" -ForegroundColor Red }
        }
        "6" {
            if ((Read-Host "删除 $account 在这台电脑上的配对和令牌？无法撤销（除非导出过）。[y/N]").Trim() -notmatch '^[Yy]') { Write-Host "已取消。"; return }
            $null = python -m musegadget.transfer --account $account delete 2>&1
            if ($LASTEXITCODE -eq 0) {
                Write-Host "已删除 $account。Muse App 里的设备记录要在 App 里另外移除。" -ForegroundColor Green
                # 守护进程在运行：其余账号随重启上线；没有账号了就停止（再启动只会一直报“未配对”）。
                if (Test-Running) {
                    if (@(Get-PairedAccountNames).Count -gt 0) { Restart-Daemon } else { Write-Host "没有账号了，停止守护进程。"; Stop-Daemon }
                }
            } else { Write-Host "删除失败。" -ForegroundColor Red }
        }
        default { Write-Host "已取消。" }
    }
}

function Invoke-Item([string]$Number) {
    switch ($Number) {
        "1" {
            if (-not (Install-Deps)) { return }
            Write-Host ""
            Write-Host "手机 Muse App - 添加设备 - 点 MuseGadget-XXXXXX。"
            Write-Host "要求确认时在这个窗口按回车；Wi-Fi 步骤随便填（电脑本身有网）。"
            Write-Host "首次运行会隐藏输入 SDK token。国内直连不通时，先选 14 填中转域名（或代理），再来配对。"
            Write-Host ""
            python winpair.py --random-addr
            if ($LASTEXITCODE -eq 0) {
                Write-Host "`n配对成功。接下来选 10 安装开机自启，或选 8 先手动启动。" -ForegroundColor Green
            } else {
                Write-Host "`n配对失败，把上面的输出或 $(Join-Path $StateDir 'winpair.log') 发给我。" -ForegroundColor Red
            }
        }
        "2" { Add-Account }
        "3" { Manage-Account }
        "4" { Export-Pairing }
        "5" {
            $views = @(Get-AccountView)
            $names = @($views | ForEach-Object { $_.name })
            if ($names.Count -lt 2) { Write-Host "只有一个账号，不用设主账号。"; return }
            $file = Join-Path $StateDir "primary.txt"
            $now = if (Test-Path $file) { (Get-Content -LiteralPath $file -Raw).Trim() } else { "" }
            if (-not $now) { $now = $names[0] }
            for ($i = 0; $i -lt $names.Count; $i++) {
                $mark = if ($names[$i] -eq $now) { "  （当前主账号）" } else { "" }
                Write-Host ("  {0}  {1}{2}" -f ($i + 1), (Format-Account $views[$i]), $mark)
            }
            $n = 0
            if (-not [int]::TryParse((Read-Host "选哪个当主账号？输入数字后回车").Trim(), [ref]$n) -or $n -lt 1 -or $n -gt $names.Count) {
                Write-Host "已取消。"; return
            }
            Set-Content -LiteralPath $file -Value $names[$n - 1] -Encoding UTF8
            Write-Host "主账号改成 $(Format-Account $views[$n - 1])，守护进程在运行的话几秒内生效，不用重启。" -ForegroundColor Green
        }
        "6" {
            $views = @(Get-AccountView)
            if ($views.Count -eq 0) { Write-Host "还没有配对的账号。"; return }
            $pick = 0
            if ($views.Count -gt 1) {
                for ($i = 0; $i -lt $views.Count; $i++) { Write-Host ("  {0}  {1}" -f ($i + 1), (Format-Account $views[$i])) }
                $n = 0
                if (-not [int]::TryParse((Read-Host "给哪个账号写备注？输入数字后回车").Trim(), [ref]$n) -or $n -lt 1 -or $n -gt $views.Count) {
                    Write-Host "已取消。"; return
                }
                $pick = $n - 1
            }
            $view = $views[$pick]
            $now = if ($view.note) { $view.note } else { "（无）" }
            $text = (Read-Host "$($view.label) 的备注，现在是 $now（最多 32 字；直接回车 = 不变，输入 - = 删除）").Trim()
            if (-not $text) { Write-Host "没有改。"; return }
            if ($text -eq "-") { $text = "" }
            $result = python -m musegadget.transfer --account $view.name note "--text=$text"
            if ($LASTEXITCODE -eq 0) { Write-Host "已保存，守护进程在运行的话几秒内显示。" -ForegroundColor Green }
            else { Write-Host "没保存：$result" -ForegroundColor Red }
        }
        "7" { Set-DeviceNames }
        { $_ -in "8", "16", "start", "start-admin" } {
            if (($Number -in @("16", "start-admin")) -and -not (Request-Admin $Number)) { Exit-AfterAdmin }
            if (Test-Running) { Write-Host "守护进程已经在运行；为避免冲突，不会再启动一个实例。" -ForegroundColor Yellow; return }
            if (-not (Install-Deps)) { return }
            Write-Host "启动中，看到 registered with the Muse 即在线。Ctrl+C 停止。"
            python (Join-Path $Here "windaemon.py") --no-token-prompt
        }
        "9" { Switch-Daemon }
        "10" {
            Write-Host "  1  普通权限"
            Write-Host "  2  管理员（推荐，能操作管理员窗口）"
            $how = (Read-Host "选哪种？直接回车 = 管理员").Trim()
            if ($how -eq "1") { Invoke-Autostart }
            elseif ($how -and $how -ne "2") { Write-Host "已取消。" }
            elseif (Request-Admin "autostart-admin" -Hidden) { Invoke-Autostart -Admin }
            elseif (-not $script:AdminCancelled) { Write-Host "已在管理员权限下安装开机自启，几秒后生效（第一行状态会变成已安装）。" -ForegroundColor Green }
        }
        "11" { Remove-Autostart }
        "12" {
            if (Test-Path $LogFile) { Get-Content -LiteralPath $LogFile -Tail 30 -Encoding UTF8 }
            else { Write-Host "还没有日志（守护进程运行后才有）：$LogFile" }
        }
        "13" {
            if (-not (Install-Deps)) { return }
            python -m musegadget.chatview
        }
        "14" { Set-NetworkRoute }
        "15" {
            New-Item -ItemType Directory -Force -Path $CommandsDir | Out-Null
            Write-Host "自定义命令文件夹：$CommandsDir"
            Write-Host "每个命令放一个 JSON 文件，文件名就是命令名（如 backup.photos.json），格式见 README。"
            Write-Host "改完要重启守护进程（选 9 停止再选 9 开启，或重启电脑）才会生效；写错的文件会被跳过，原因记在日志里。"
            Start-Process explorer.exe $CommandsDir
        }
        "18" {
            if (-not (Install-Deps)) { return }
            python -m musegadget.options
        }
        "17" {
            if ([string]$env:SESSIONNAME -like "Console*") { Connect-Console; return }
            if (Request-Admin "17") { Connect-Console } else { Exit-AfterAdmin }
        }
        "autostart" { Invoke-Autostart }
        "autostart-admin" { if (Request-Admin "autostart-admin" -Hidden) { Invoke-Autostart -Admin } else { Exit-AfterAdmin } }
        "autostart-remove" { Remove-Autostart }
        "daemon-start" { Start-Daemon }
        "daemon-stop" { Stop-Daemon }
        "daemon-restart" { Restart-Daemon }
        "rdp-confirmed" {
            if ([string]$env:SESSIONNAME -like "Console*") { Connect-Console -Confirmed; return }
            if (Request-Admin "rdp-confirmed" -Hidden) { Connect-Console -Confirmed } else { Exit-AfterAdmin }
        }
        default { Write-Host "没有这个选项。" }
    }
}

if ($Item -eq "tray") { Start-Tray; exit }
if ($Item -eq "menu") { $Item = "" }

if ($Item) {
    $interactiveItems = @("1", "2", "3", "4", "5", "6", "7", "10", "12", "13", "14", "17", "18")
    $headlessItems = @("9", "11", "15", "autostart", "autostart-admin", "autostart-remove", "daemon-start", "daemon-stop", "daemon-restart", "rdp-confirmed")
    $transcriptStarted = $false
    if ($Item -in $headlessItems) {
        New-Item -ItemType Directory -Force -Path $StateDir | Out-Null
        $actionLog = Join-Path $StateDir "gui-actions.log"
        if ((Test-Path $actionLog) -and (Get-Item $actionLog).Length -gt 2097152) {
            Move-Item -LiteralPath $actionLog -Destination ($actionLog + ".old") -Force
        }
        try { Start-Transcript -Path $actionLog -Append -Force | Out-Null; $transcriptStarted = $true } catch {}
    }
    Invoke-Item $Item
    if ($transcriptStarted) { try { Stop-Transcript | Out-Null } catch {} }
    if ($Item -in $interactiveItems) { Read-Host "`n按回车关闭" | Out-Null }
    if ($script:AdminCancelled) { exit $ExitCancelled }
    exit
}

while ($true) {
    Clear-Host
    Write-Host "=========================================="
    Write-Host "  Muse Gadget Windows"
    Write-Host "=========================================="
    Show-Status
    Write-Host ""
    Write-Host "【账号】"
    Write-Host "  1  配对设备（只做一次，需先用 Zadig 换驱动）"
    Write-Host "  2  添加账号（剪贴板 / 粘贴 / 文件导入，或蓝牙配对）"
    Write-Host "  3  管理账号（换令牌、重新配对、替换配对、导出、忘记、删除）"
    Write-Host "  4  导出配对（拿到另一台电脑或手机上导入）"
    Write-Host "  5  设定主账号（多账号时，它随时能拿到控制权）"
    Write-Host "  6  给账号写备注（显示在账号名字旁边）"
    Write-Host "  7  改设备名称（Muse 里显示的名字，不改系统机器名）"
    Write-Host "【运行】"
    Write-Host "  8  启动（当前窗口，Ctrl+C 停止）"
    Write-Host ("  9  " + $(if (Test-Running) { "停止守护进程" } else { "后台启动守护进程" }) + "（开关）")
    Write-Host " 10  安装开机自启（可选普通 / 管理员，推荐管理员）"
    Write-Host " 11  卸载开机自启"
    Write-Host " 12  查看最近日志"
    Write-Host " 13  对话（账号之间互发的消息）"
    Write-Host "【设置】"
    Write-Host " 14  网络：代理 / 中转域名（国内直连被重置时用）"
    Write-Host " 15  自定义命令文件夹"
    Write-Host " 18  操作提示：屏幕浮层 / 平滑鼠标 / 操作反馈发到聊天"
    Write-Host "【Windows 专用】"
    Write-Host " 16  以管理员启动（可控制管理员窗口）"
    Write-Host " 17  断开远程桌面但保持桌面活动（系统远程桌面用）"
    Write-Host "  0  退出"
    Write-Host ""
    $pick = (Read-Host "请输入数字后回车").Trim()
    if ($pick -eq "0") { break }
    Invoke-Item $pick
    Read-Host "`n按回车返回菜单" | Out-Null
}
