<#
  Muse Gadget Windows 菜单：配对、启动、开机自启、停止、日志、保持远程桌面活动。
  由 Muse-Gadget.bat 调用；Muse-Gadget.ps1 <1-13> 直接执行某一项。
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

# Not admin: reopen this script elevated on the same item; $false here.
function Request-Admin([string]$Number) {
    if (Test-Admin) { return $true }
    Start-Process powershell -Verb RunAs -ArgumentList @(
        "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"", $Number)
    return $false
}

function Get-Daemons {
    @(Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
        Where-Object { $_.CommandLine -like "*windaemon.py*" })
}

function Get-AutostartTask { Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue }

# 普通权限读不到管理员进程的命令行，所以自启任务的状态也要算上。
function Test-Running {
    $task = Get-AutostartTask
    ($task -and $task.State -eq "Running") -or (Get-Daemons).Count -gt 0
}

function Show-Status {
    $task = Get-AutostartTask
    $paired = Test-Path (Join-Path $StateDir "pairing.json")
    Write-Host ("  配对：    " + $(if ($paired) { "已配对" } else { "未配对" }))
    Write-Host ("  开机自启：" + $(if ($task) { "已安装（" + $task.Principal.RunLevel + "）" } else { "未安装" }))
    Write-Host ("  守护进程：" + $(if (Test-Running) { "运行中" } else { "未运行" }))
}

# Two daemons with one identity fight over the session: stop any running one.
function Stop-Daemons {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Get-Daemons | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}

# 菜单 7：在跑就停，没跑就在后台开（装了自启就按自启的权限开）。
function Switch-Daemon {
    $task = Get-AutostartTask
    $elevated = $task -and $task.Principal.RunLevel -eq "Highest"
    if ($elevated -and -not (Request-Admin "7")) { exit }
    if (Test-Running) {
        Stop-Daemons
        Start-Sleep -Seconds 1
        if (Test-Running) { Write-Host "没停掉，试试以管理员打开菜单再选 7。" -ForegroundColor Red }
        else { Write-Host "已停止。" -ForegroundColor Green }
        return
    }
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
    Write-Host "已在后台启动，几秒后上线。再选 7 停止，选 8 看日志。" -ForegroundColor Green
}

$OcrPackages = @("winrt-runtime", "winrt-Windows.Media.Ocr", "winrt-Windows.Globalization",
    "winrt-Windows.Graphics.Imaging", "winrt-Windows.Storage.Streams",
    "winrt-Windows.Foundation", "winrt-Windows.Foundation.Collections")

function Install-Deps {
    if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
        Write-Host "没找到 Python。去 python.org 装 3.11 以上，安装时勾选 Add python.exe to PATH。" -ForegroundColor Red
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
    # 屏幕识字（screen.ocr）是可选的：装不上只是这个功能不可用，不影响其他功能。
    python -c "import winrt.windows.media.ocr" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "正在安装屏幕识字组件..."
        python -m pip install --no-warn-script-location --disable-pip-version-check $OcrPackages
        if ($LASTEXITCODE -ne 0) {
            Write-Host "屏幕识字组件安装失败，识字功能暂不可用，其他功能正常。" -ForegroundColor Yellow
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

# 远程桌面（RDP）会话一断开，桌面就不再绘制：截图全黑、输入无效。
# tscon 把当前会话转给本机控制台：远程窗口断开，桌面继续运行。需要管理员。
function Connect-Console {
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
    if ((Read-Host "确定要断开吗？输入 y 回车").Trim() -ne "y") { Write-Host "已取消。"; return }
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
    $hint = if (Test-Running) { "选 7 停止再选 7 开启后生效。" } else { "下次启动生效。" }
    Write-Host "已保存。$hint" -ForegroundColor Green
}

function Invoke-Item([string]$Number) {
    switch ($Number) {
        "1" {
            if (-not (Install-Deps)) { return }
            Write-Host ""
            Write-Host "手机 Muse App - 添加设备 - 点 MuseGadget-XXXXXX。"
            Write-Host "要求确认时在这个窗口按回车；Wi-Fi 步骤随便填（电脑本身有网）。"
            Write-Host "首次运行会隐藏输入 SDK token。需要代理就写进同目录 proxy.txt（http://地址:端口 或 socks5://用户名:密码@地址:端口，可写多行自动选最快）。"
            Write-Host ""
            python winpair.py --random-addr
            if ($LASTEXITCODE -eq 0) {
                Write-Host "`n配对成功。接下来选 5 安装开机自启，或选 2 先手动启动。" -ForegroundColor Green
            } else {
                Write-Host "`n配对失败，把上面的输出或 winpair.log 发给我。" -ForegroundColor Red
            }
        }
        { $_ -in "2", "3" } {
            if ($Number -eq "3" -and -not (Request-Admin "3")) { exit }
            if (-not (Install-Deps)) { return }
            Stop-Daemons
            Write-Host "启动中，看到 registered with the Muse 即在线。Ctrl+C 停止。"
            python windaemon.py
        }
        "4" { Invoke-Autostart }
        "5" { if (Request-Admin "5") { Invoke-Autostart -Admin } else { exit } }
        "6" { & (Join-Path $Here "uninstall-autostart.ps1") }
        "7" { Switch-Daemon }
        "8" {
            if (Test-Path $LogFile) { Get-Content -LiteralPath $LogFile -Tail 30 -Encoding UTF8 }
            else { Write-Host "还没有日志（守护进程运行后才有）：$LogFile" }
        }
        "9" {
            if ([string]$env:SESSIONNAME -like "Console*") { Connect-Console; return }
            if (Request-Admin "9") { Connect-Console } else { exit }
        }
        "10" {
            New-Item -ItemType Directory -Force -Path $CommandsDir | Out-Null
            Write-Host "自定义命令文件夹：$CommandsDir"
            Write-Host "每个命令放一个 JSON 文件，文件名就是命令名（如 backup.photos.json），格式见 README。"
            Write-Host "改完要重启守护进程（选 7 停止再选 7 开启，或重启电脑）才会生效；写错的文件会被跳过，原因记在日志里。"
            Start-Process explorer.exe $CommandsDir
        }
        "11" {
            if (-not (Install-Deps)) { return }
            $name = (Read-Host "给这个账号起个名字（字母、数字、- 或 _，如 work）").Trim()
            if ($name -notmatch '^[A-Za-z0-9_-]{1,32}$' -or $name -eq "main") { Write-Host "名字不合规。"; return }
            Write-Host "用另一个账号的手机 Muse App 添加设备，SDK token 填那个账号的。"
            python winpair.py --random-addr --account $name
            if ($LASTEXITCODE -eq 0) {
                Write-Host "`n配对成功。重启守护进程（选 7 停止再选 7 开启，或重启电脑）后所有账号一起在线。" -ForegroundColor Green
            } else {
                Write-Host "`n配对失败，把上面的输出发给我。" -ForegroundColor Red
            }
        }
        "12" {
            $names = @()
            if (Test-Path (Join-Path $StateDir "pairing.json")) { $names += "main" }
            $extra = Join-Path $StateDir "accounts"
            if (Test-Path $extra) {
                Get-ChildItem -LiteralPath $extra -Directory | Sort-Object Name | ForEach-Object {
                    if (Test-Path (Join-Path $_.FullName "pairing.json")) { $names += $_.Name }
                }
            }
            if ($names.Count -lt 2) { Write-Host "只有一个账号，不用设主账号。"; return }
            $file = Join-Path $StateDir "primary.txt"
            $now = if (Test-Path $file) { (Get-Content -LiteralPath $file -Raw).Trim() } else { "" }
            if (-not $now) { $now = $names[0] }
            for ($i = 0; $i -lt $names.Count; $i++) {
                $mark = if ($names[$i] -eq $now) { "  （当前主账号）" } else { "" }
                Write-Host ("  {0}  {1}{2}" -f ($i + 1), $names[$i], $mark)
            }
            $n = 0
            if (-not [int]::TryParse((Read-Host "选哪个当主账号？输入数字后回车").Trim(), [ref]$n) -or $n -lt 1 -or $n -gt $names.Count) {
                Write-Host "已取消。"; return
            }
            Set-Content -LiteralPath $file -Value $names[$n - 1] -Encoding UTF8
            Write-Host "主账号改成 $($names[$n - 1])，守护进程在运行的话几秒内生效，不用重启。" -ForegroundColor Green
        }
        "13" { Set-DeviceNames }
        default { Write-Host "没有这个选项。" }
    }
}

if ($Item) {
    Invoke-Item $Item
    Read-Host "`n按回车关闭" | Out-Null
    exit
}

while ($true) {
    Clear-Host
    Write-Host "=========================================="
    Write-Host "  Muse Gadget Windows"
    Write-Host "=========================================="
    Show-Status
    Write-Host ""
    Write-Host "  1  配对设备（只做一次，需先用 Zadig 换驱动）"
    Write-Host "  2  启动（当前窗口，Ctrl+C 停止）"
    Write-Host "  3  以管理员启动（可控制管理员窗口）"
    Write-Host "  4  安装开机自启（普通权限）"
    Write-Host "  5  安装开机自启（管理员，推荐）"
    Write-Host "  6  卸载开机自启"
    Write-Host ("  7  " + $(if (Test-Running) { "停止守护进程" } else { "后台启动守护进程" }) + "（开关）")
    Write-Host "  8  查看最近日志"
    Write-Host "  9  断开远程桌面但保持桌面活动（系统远程桌面用）"
    Write-Host " 10  打开自定义命令文件夹"
    Write-Host " 11  再配对一个 Muse 账号（多账号控制这台电脑）"
    Write-Host " 12  设定主账号（多账号时，它随时能拿到控制权）"
    Write-Host " 13  改 Muse 里显示的设备名称（不改系统机器名）"
    Write-Host "  0  退出"
    Write-Host ""
    $pick = (Read-Host "请输入数字后回车").Trim()
    if ($pick -eq "0") { break }
    Invoke-Item $pick
    Read-Host "`n按回车返回菜单" | Out-Null
}
