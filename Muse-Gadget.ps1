<#
  Muse Gadget Windows 菜单：配对、启动、开机自启、停止、日志、保持远程桌面活动。
  由 Muse-Gadget.bat 调用；Muse-Gadget.ps1 <1-10> 直接执行某一项。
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

function Show-Status {
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    $daemons = Get-Daemons
    $paired = Test-Path (Join-Path $StateDir "pairing.json")
    Write-Host ("  配对：    " + $(if ($paired) { "已配对" } else { "未配对" }))
    Write-Host ("  开机自启：" + $(if ($task) { "已安装（" + $task.Principal.RunLevel + "）" } else { "未安装" }))
    Write-Host ("  守护进程：" + $(if ($daemons.Count) { "运行中（pid " + ($daemons.ProcessId -join ",") + "）" } else { "未运行" }))
}

# Two daemons with one identity fight over the session: stop any running one.
function Stop-Daemons {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Get-Daemons | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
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
        "7" { Stop-Daemons; Write-Host "已停止。" }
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
            Write-Host "改完要重启守护进程（选 7 再选 2，或重启电脑）才会生效；写错的文件会被跳过，原因记在日志里。"
            Start-Process explorer.exe $CommandsDir
        }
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
    Write-Host "  7  停止守护进程"
    Write-Host "  8  查看最近日志"
    Write-Host "  9  断开远程桌面但保持桌面活动（系统远程桌面用）"
    Write-Host " 10  打开自定义命令文件夹"
    Write-Host "  0  退出"
    Write-Host ""
    $pick = (Read-Host "请输入数字后回车").Trim()
    if ($pick -eq "0") { break }
    Invoke-Item $pick
    Read-Host "`n按回车返回菜单" | Out-Null
}
