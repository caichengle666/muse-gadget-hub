# Muse Gadget Windows one-line install / update (PowerShell 5.1+):
#   irm https://raw.githubusercontent.com/caichengle666/muse-gadget-hub/main/install.ps1 | iex
# Saved locally, run it the same way so the Chinese text is read as UTF-8:
#   Get-Content -Raw -Encoding UTF8 .\install.ps1 | iex
# This file is UTF-8 WITHOUT a BOM on purpose: a BOM breaks "irm | iex".
#
# Options (environment variables, set before the command):
#   $env:MUSEGADGET_DIR = "D:\MuseGadget"    install directory. Without it an existing install is
#                                            found (running daemon/control center, the MuseGadgetWin
#                                            task, shortcuts) and updated in place; a new machine
#                                            gets %LOCALAPPDATA%\Programs\MuseGadget (or the typed one)
#   $env:MUSEGADGET_YES = "1"                ask nothing, take every default
#   $env:MUSEGADGET_VERSION = "v0.2.15"      a given release instead of the newest
#   $env:MUSEGADGET_NO_LAUNCH = "1"          do not open the control center at the end
# The state (pairing, accounts, custom commands) lives in %LOCALAPPDATA%\MuseGadgetWin
# and is never touched. Everything runs inside one script block: nothing calls exit,
# so the PowerShell window stays open, and a partial download runs nothing.

& {
    $ErrorActionPreference = "Stop"
    $Repo = if ($env:MUSEGADGET_REPO) { $env:MUSEGADGET_REPO } else { "caichengle666/muse-gadget-hub" }
    $Asset = "muse-gadget-windows.zip"
    $DefaultDir = if ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA "Programs\MuseGadget" } else { "" }
    $Keep = @("proxy.txt", "relay.txt")          # the owner's files: never written (as musegadget.updater)
    $Managed = @("musegadget", "tests")          # stale files here are removed (as musegadget.updater)
    $TaskName = "MuseGadgetWin"
    $State = @{ Quiet = ($env:MUSEGADGET_YES -eq "1") -or (-not [Environment]::UserInteractive) }

    function Say([string]$Text, [string]$Color = "Gray") { Write-Host $Text -ForegroundColor $Color }
    function Fail([string]$Text) { throw [System.InvalidOperationException]::new($Text) }

    function Ask([string]$Prompt) {
        if ($State.Quiet) { return "" }
        try { return [string](Read-Host $Prompt) } catch { $State.Quiet = $true; return "" }
    }

    # Ask-YesNo "question [Y/n]" $true -> $true for yes; Enter (or no console) takes the default.
    function Ask-YesNo([string]$Prompt, [bool]$Default) {
        $reply = (Ask $Prompt).Trim().ToLower()
        if ($reply -in @("y", "yes", "是")) { return $true }
        if ($reply -in @("n", "no", "否")) { return $false }
        return $Default
    }

    function Get-Headers([switch]$Api) {
        $h = @{ "User-Agent" = "muse-gadget-install" }
        if ($Api) {
            $h["Accept"] = "application/vnd.github+json"
            # Optional, raises the API limit; never printed.
            if ($env:MUSEGADGET_GITHUB_TOKEN) { $h["Authorization"] = "Bearer " + $env:MUSEGADGET_GITHUB_TOKEN }
        }
        return $h
    }

    function Save-Url([string]$Url, [string]$OutFile) {
        $old = $ProgressPreference
        $ProgressPreference = "SilentlyContinue"   # the 5.1 progress bar slows downloads to a crawl
        try { Invoke-WebRequest -UseBasicParsing -Uri $Url -OutFile $OutFile -Headers (Get-Headers) -TimeoutSec 300 }
        finally { $ProgressPreference = $old }
    }

    # "3.12" as a [version], or $null: no python.exe on PATH, or only the Microsoft Store stub.
    function Get-PythonVersion {
        $ErrorActionPreference = "Continue"
        $cmd = Get-Command python.exe -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $cmd) { return $null }
        try { $out = & $cmd.Source -c "import sys; print(sys.version_info[0], sys.version_info[1])" 2>$null } catch { return $null }
        if ($LASTEXITCODE -ne 0 -or -not $out) { return $null }
        $parts = ([string]($out | Select-Object -First 1)).Trim() -split "\s+"
        if ($parts.Count -lt 2) { return $null }
        try { return [version]("{0}.{1}" -f $parts[0], $parts[1]) } catch { return $null }
    }

    function Update-SessionPath {
        $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
        $user = [Environment]::GetEnvironmentVariable("Path", "User")
        $env:Path = (@($machine, $user) | Where-Object { $_ }) -join ";"
    }

    function Ensure-Python {
        $min = [version]"3.10"
        $found = Get-PythonVersion
        if ($found -and $found -ge $min) { Say "Python $found：可用。" "Green"; return }
        if ($found) { Say "现在的 Python 是 $found，需要 3.10 以上。" "Yellow" }
        else { Say "没找到 Python（需要 3.10 以上，控制中心和守护进程都靠它运行）。" "Yellow" }
        $winget = Get-Command winget.exe -ErrorAction SilentlyContinue
        if (-not $winget) {
            Say "请到 https://www.python.org/downloads/ 安装 Python 3.10 以上，安装时勾选 Add python.exe to PATH。" "Yellow"
            Say "程序文件照常安装，装好 Python 后打开控制中心即可。" "Yellow"
            return
        }
        if (-not (Ask-YesNo "用 winget 安装 Python 3.12（只装给当前用户，不需要管理员）？[y/N]" $false)) {
            Say "跳过。请到 https://www.python.org/downloads/ 安装 Python 3.10 以上，安装时勾选 Add python.exe to PATH。" "Yellow"
            return
        }
        Say "正在用 winget 安装 Python 3.12，需要一两分钟..."
        $ErrorActionPreference = "Continue"
        & $winget.Source install --id Python.Python.3.12 -e --scope user --accept-package-agreements --accept-source-agreements `
            --override "/quiet InstallAllUsers=0 PrependPath=1 Include_launcher=1 InstallLauncherAllUsers=0"
        $code = $LASTEXITCODE
        $ErrorActionPreference = "Stop"
        Update-SessionPath
        $found = Get-PythonVersion
        if (-not $found) {
            # Installed but PATH not visible yet: use it in this window, the control center started below inherits it.
            $exe = Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"
            if (Test-Path -LiteralPath $exe) {
                $env:Path = (Split-Path -Parent $exe) + ";" + (Join-Path (Split-Path -Parent $exe) "Scripts") + ";" + $env:Path
                $found = Get-PythonVersion
            }
        }
        if ($found -and $found -ge $min) { Say "Python $found 已装好。" "Green" }
        else {
            Say "winget 没能装好 Python（返回码 $code）。请到 https://www.python.org/downloads/ 手动安装，勾选 Add python.exe to PATH。" "Yellow"
        }
    }

    function Test-Writable([string]$Dir) {
        try {
            New-Item -ItemType Directory -Force -Path $Dir | Out-Null
            $probe = Join-Path $Dir (".write-test-" + [guid]::NewGuid().ToString("N"))
            [IO.File]::WriteAllText($probe, "ok")
            Remove-Item -LiteralPath $probe -Force
            return $true
        } catch { return $false }
    }

    # A typed path as an absolute folder, or $null with the reason shown.
    function Resolve-InstallDir([string]$Text) {
        $t = [Environment]::ExpandEnvironmentVariables($Text.Trim().Trim('"').Trim("'")).Replace("/", "\")
        if (-not $t) { return $null }
        if ($t -match '^[A-Za-z]:\\?$') {
            $t = $t.Substring(0, 2) + "\MuseGadget"
            Say "只写了盘符，装到 $($t)。"
        }
        if (-not [IO.Path]::IsPathRooted($t) -or $t -notmatch '^([A-Za-z]:\\|\\\\)') {
            Say "请写完整路径，比如 D:\MuseGadget。" "Yellow"; return $null
        }
        try { $t = [IO.Path]::GetFullPath($t).TrimEnd("\") } catch { Say "路径不合法：$t" "Yellow"; return $null }
        if ($t -match '^[A-Za-z]:$') { Say "不能直接装在盘符根目录，请写一个文件夹，比如 $t\MuseGadget。" "Yellow"; return $null }
        $root = [IO.Path]::GetPathRoot($t)
        if (-not (Test-Path -LiteralPath $root)) { Say "找不到 $root 这个盘。" "Yellow"; return $null }
        if (-not (Test-Writable $t)) {
            Say "$t 写不进去（可能需要管理员权限）。自动更新也要能写这个目录，请换一个，比如 D:\MuseGadget。" "Yellow"
            return $null
        }
        return $t
    }

    function Test-Installed([string]$Dir) {
        (Test-Path -LiteralPath (Join-Path $Dir "windaemon.py")) -and
            (Test-Path -LiteralPath (Join-Path $Dir "musegadget\__init__.py"))
    }

    # ---- Finding an existing install (updated in place, wherever it lives) ----
    # An install folder: windaemon.py plus the program's package (musegadget\) or the menu
    # (Muse-Gadget.ps1, as in older manual installs such as D:\winpair).
    function Test-InstallLike([string]$Dir) {
        if (-not $Dir) { return $false }
        try {
            return ((Test-Path -LiteralPath (Join-Path $Dir "windaemon.py") -PathType Leaf) -and (
                (Test-Path -LiteralPath (Join-Path $Dir "musegadget") -PathType Container) -or
                (Test-Path -LiteralPath (Join-Path $Dir "Muse-Gadget.ps1") -PathType Leaf)))
        } catch { return $false }
    }

    # A folder as one comparable absolute path ("" when it is not one).
    function Get-NormalDir([string]$Dir) {
        $t = ([string]$Dir).Trim().Trim('"')
        if (-not $t) { return "" }
        try {
            $t = [Environment]::ExpandEnvironmentVariables($t)
            if (-not [IO.Path]::IsPathRooted($t)) { return "" }
            $full = [IO.Path]::GetFullPath($t)
            $root = [IO.Path]::GetPathRoot($full)
            if ($full.Length -gt $root.Length) { $full = $full.TrimEnd([char[]]@('\', '/')) }
            return $full
        } catch { return "" }
    }

    # The folder of the windaemon.py a command line runs, or "" (a relative script
    # path with no known working directory cannot be placed).
    function Get-ScriptDirFromCommand([string]$Text, [string]$WorkDir = "") {
        if (-not $Text) { return "" }
        $m = [regex]::Match($Text, '"([^"]*windaemon\.py)"|''([^'']*windaemon\.py)''|(\S*windaemon\.py)', "IgnoreCase")
        if (-not $m.Success) { return "" }
        $script = $m.Groups[3].Value
        if ($m.Groups[1].Success) { $script = $m.Groups[1].Value }
        elseif ($m.Groups[2].Success) { $script = $m.Groups[2].Value }
        try {
            $script = [Environment]::ExpandEnvironmentVariables($script)
            if (-not [IO.Path]::IsPathRooted($script)) {
                if (-not $WorkDir) { return "" }
                $script = Join-Path ([Environment]::ExpandEnvironmentVariables($WorkDir.Trim('"'))) $script
            }
            return (Split-Path -Parent ([IO.Path]::GetFullPath($script)))
        } catch { return "" }
    }

    # (a) Running daemons (python/pythonw with windaemon.py) and control centers.
    # An elevated daemon seen from a normal window has no CommandLine: skipped here,
    # the task, shortcuts and default folder below still find that install.
    function Get-RunningInstallDirs {
        $procs = @()
        try { $procs = @(Get-CimInstance Win32_Process -Filter "Name like 'python%'" -ErrorAction Stop) } catch {}
        foreach ($p in $procs) {
            $cmd = ""
            try { $cmd = [string]$p.CommandLine } catch {}
            if ($cmd -notlike "*windaemon.py*") { continue }
            Get-ScriptDirFromCommand $cmd
        }
        foreach ($p in @(Get-Process -Name "Muse-Gadget-Gui" -ErrorAction SilentlyContinue)) {
            $path = ""
            try { $path = [string]$p.Path } catch {}
            if ($path) { Split-Path -Parent $path }
        }
    }

    # What a .lnk points at, or $null.
    function Get-ShortcutInfo([string]$Path) {
        try {
            $link = (New-Object -ComObject WScript.Shell).CreateShortcut($Path)
            return @{ Target = [string]$link.TargetPath; Arguments = [string]$link.Arguments; WorkDir = [string]$link.WorkingDirectory }
        } catch { return $null }
    }

    # The install folders a shortcut points at: the windaemon.py it runs, or the folder of
    # the control center / menu it opens.
    function Get-ShortcutDirs([string]$Path) {
        $info = Get-ShortcutInfo $Path
        if (-not $info) { return }
        $d = Get-ScriptDirFromCommand ($info.Target + " " + $info.Arguments) $info.WorkDir
        if ($d) { $d }
        if ($info.Target -and ((Split-Path -Leaf $info.Target) -like "Muse-Gadget*")) { Split-Path -Parent $info.Target }
        if ($info.WorkDir) { $info.WorkDir }
    }

    # (b) Autostart: the MuseGadgetWin task (install-autostart.ps1 / the control center),
    # plus a Run value or Startup shortcut someone set up by hand for windaemon.py.
    function Get-AutostartInstallDirs {
        $task = $null
        try { $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue } catch {}
        if ($task) {
            foreach ($a in @($task.Actions)) {
                $wd = ""
                try { $wd = [string]$a.WorkingDirectory } catch {}
                $d = Get-ScriptDirFromCommand ([string]$a.Arguments) $wd
                if ($d) { $d }
                if ($wd) { $wd }
            }
        }
        try {
            $run = Get-ItemProperty -LiteralPath "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run" -ErrorAction Stop
            foreach ($prop in $run.PSObject.Properties) {
                $v = [string]$prop.Value
                if ($v -like "*windaemon.py*") { Get-ScriptDirFromCommand $v }
            }
        } catch {}
        $startup = ""
        try { $startup = [Environment]::GetFolderPath("Startup") } catch {}
        if ($startup -and (Test-Path -LiteralPath $startup)) {
            foreach ($lnk in @(Get-ChildItem -LiteralPath $startup -Filter *.lnk -File -ErrorAction SilentlyContinue)) {
                $info = Get-ShortcutInfo $lnk.FullName
                if ($info -and (($info.Target + " " + $info.Arguments) -match "windaemon\.py|Muse-Gadget")) { Get-ShortcutDirs $lnk.FullName }
            }
        }
    }

    # (c) The start-menu and desktop shortcuts this installer creates.
    function Get-ShortcutInstallDirs {
        foreach ($folder in @("Programs", "Desktop")) {
            $base = ""
            try { $base = [Environment]::GetFolderPath($folder) } catch {}
            if (-not $base) { continue }
            $lnk = Join-Path $base "Muse Gadget.lnk"
            if (Test-Path -LiteralPath $lnk) { Get-ShortcutDirs $lnk }
        }
    }

    # Every distinct install found, most telling first: running (a), autostart (b),
    # shortcuts (c), the default folder (d). Each is @{ Dir; Source }. Never throws.
    function Find-ExistingInstalls {
        $sources = @(
            @{ Name = "正在运行"; Fn = "Get-RunningInstallDirs" },
            @{ Name = "开机自启"; Fn = "Get-AutostartInstallDirs" },
            @{ Name = "快捷方式"; Fn = "Get-ShortcutInstallDirs" })
        $seen = @{}
        $found = New-Object System.Collections.ArrayList
        foreach ($s in $sources + @(@{ Name = "默认目录"; Fn = "" })) {
            $dirs = @()
            $fn = [string]$s.Fn
            if ($fn) { try { $dirs = @(& $fn) } catch { $dirs = @() } }
            elseif ($DefaultDir) { $dirs = @($DefaultDir) }
            foreach ($raw in $dirs) {
                $d = Get-NormalDir ([string]$raw)
                if (-not $d -or $seen.ContainsKey($d.ToLower())) { continue }
                $seen[$d.ToLower()] = $true
                if (Test-InstallLike $d) { [void]$found.Add(@{ Dir = $d; Source = $s.Name }) }
            }
        }
        foreach ($f in $found) { $f }
    }

    function Get-InstalledVersion([string]$Dir) {
        try {
            $text = [IO.File]::ReadAllText((Join-Path $Dir "musegadget\__init__.py"))
            if ($text -match '__version__\s*=\s*"([^"]+)"') { return $Matches[1] }
        } catch {}
        return ""
    }

    function Test-Under([string]$Path, [string]$Dir) {
        $Path -and $Path.IndexOf($Dir + "\", [StringComparison]::OrdinalIgnoreCase) -ge 0
    }

    # Close the control center and daemons running from this folder; $true when the
    # autostart task was running there and should be started again afterwards.
    function Stop-Running([string]$Dir) {
        $restartTask = $false
        foreach ($p in @(Get-Process -Name "Muse-Gadget-Gui" -ErrorAction SilentlyContinue)) {
            $path = $null
            try { $path = $p.Path } catch {}
            if (Test-Under $path $Dir) {
                Say "先关闭正在运行的控制中心..."
                try { Stop-Process -Id $p.Id -Force } catch { Say "控制中心没关掉，继续更新。" "Yellow" }
            }
        }
        $task = $null
        try { $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue } catch {}
        if ($task -and $task.State -eq "Running") {
            $here = ""
            try { $here = [string]$task.Actions[0].WorkingDirectory } catch {}
            if ($here.TrimEnd("\") -ieq $Dir) {
                Say "先停止开机自启任务..."
                try { Stop-ScheduledTask -TaskName $TaskName -ErrorAction Stop; $restartTask = $true }
                catch { Say "开机自启任务是管理员模式，这里停不了；装完请在控制中心里停止再启动守护进程，新版本才生效。" "Yellow" }
            }
        }
        try {
            $daemons = @(Get-CimInstance Win32_Process -Filter "Name like 'python%'" -ErrorAction Stop |
                Where-Object { (Test-Under $_.CommandLine $Dir) -and $_.CommandLine -like "*windaemon.py*" })
            foreach ($d in $daemons) {
                Say "先停止正在运行的守护进程..."
                try { Stop-Process -Id $d.ProcessId -Force; $State.StoppedDaemon = $true } catch { Say "守护进程没停掉，装完请在控制中心里停止再启动。" "Yellow" }
            }
        } catch {}
        Start-Sleep -Seconds 1
        return $restartTask
    }

    # The newest final release with the Windows zip; ios-v* and pre-releases are skipped,
    # a pre-release only when no final release has it. Without the API (rate limit):
    # github.com's /releases/latest download link, unchecked.
    function Find-Release {
        $api = "https://api.github.com/repos/$Repo/releases"
        $releases = $null
        try {
            if ($env:MUSEGADGET_VERSION) {
                $tag = $env:MUSEGADGET_VERSION.Trim()
                if ($tag -notmatch '^(v|ios-)') { $tag = "v" + $tag }
                try { $releases = @(Invoke-RestMethod -Uri "$api/tags/$tag" -Headers (Get-Headers -Api) -TimeoutSec 30) }
                catch {
                    return @{ Tag = $tag; Url = "https://github.com/$Repo/releases/download/$tag/$Asset"; Digest = ""; Sums = "" }
                }
            } else {
                $releases = Invoke-RestMethod -Uri "$api`?per_page=50" -Headers (Get-Headers -Api) -TimeoutSec 30
            }
        } catch {
            return @{ Tag = ""; Url = "https://github.com/$Repo/releases/latest/download/$Asset"; Digest = ""; Sums = "" }
        }
        $usable = @($releases | Where-Object {
            -not $_.draft -and -not ([string]$_.tag_name).StartsWith("ios-") -and
            @($_.assets | Where-Object { $_.name -eq $Asset }).Count -gt 0 })
        $final = @($usable | Where-Object { -not $_.prerelease })
        $pick = if ($final.Count -gt 0) { $final[0] } elseif ($usable.Count -gt 0) { $usable[0] } else { $null }
        if (-not $pick) { Fail "GitHub 上没有找到带 $Asset 的版本。" }
        $a = @($pick.assets | Where-Object { $_.name -eq $Asset })[0]
        $digest = [string]$a.digest
        $digest = if ($digest.StartsWith("sha256:")) { $digest.Substring(7) } else { "" }
        $sums = @($pick.assets | Where-Object { $_.name -eq "SHA256SUMS" })
        $sumsUrl = if ($sums.Count -gt 0) { [string]$sums[0].browser_download_url } else { "" }
        return @{ Tag = [string]$pick.tag_name; Url = [string]$a.browser_download_url; Digest = $digest; Sums = $sumsUrl }
    }

    function Copy-WithRetry([string]$Source, [string]$Target) {
        $old = $Target + ".old"
        if (Test-Path -LiteralPath $old) { try { Remove-Item -LiteralPath $old -Force } catch {} }
        try { Copy-Item -LiteralPath $Source -Destination $Target -Force; return }
        catch {
            # A file in use (a running exe) can still be renamed aside, as the updater does.
            if (-not (Test-Path -LiteralPath $Target)) { throw }
            if (Test-Path -LiteralPath $old) { $old = $Target + "." + [guid]::NewGuid().ToString("N").Substring(0, 8) + ".old" }
            Move-Item -LiteralPath $Target -Destination $old -Force
            Copy-Item -LiteralPath $Source -Destination $Target -Force
        }
    }

    function New-Shortcut([string]$Path, [string]$Target, [string]$Dir) {
        $shell = New-Object -ComObject WScript.Shell
        $link = $shell.CreateShortcut($Path)
        $link.TargetPath = $Target
        $link.WorkingDirectory = $Dir
        $icon = Join-Path $Dir "windows\muse-gadget.ico"
        if ($Target -like "*.exe") { $link.IconLocation = "$Target,0" }
        elseif (Test-Path -LiteralPath $icon) { $link.IconLocation = $icon }
        $link.Description = "Muse Gadget 控制中心"
        $link.Save()
    }

    # ------------------------------------------------------------------
    try {
        try {
            [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        } catch {}

        Say "=========================================="
        Say "  Muse Gadget Windows 一键安装" "Cyan"
        Say "=========================================="
        if ($env:OS -ne "Windows_NT") { Fail "这个脚本只用于 Windows。Linux 请运行：curl -fsSL https://raw.githubusercontent.com/$Repo/main/install.sh | bash" }
        if (-not $env:LOCALAPPDATA) { Fail "读不到 LOCALAPPDATA 环境变量。" }

        # ---- 1. Python ----
        Ensure-Python

        # ---- 2. Install directory ----
        # An existing install is updated where it is (whatever folder it was put in);
        # only a machine without one is asked. MUSEGADGET_DIR overrides both.
        $Dir = $null
        $detected = $false
        if ($env:MUSEGADGET_DIR) {
            $Dir = Resolve-InstallDir $env:MUSEGADGET_DIR
            if (-not $Dir) { Fail "MUSEGADGET_DIR 指定的目录不能用：$($env:MUSEGADGET_DIR)" }
        } else {
            $installs = @(Find-ExistingInstalls)
            if ($installs.Count -gt 0) {
                $Dir = $installs[0].Dir
                $detected = $true
                Say "检测到已安装在 $Dir，将原地更新。" "Cyan"
                if ($installs.Count -gt 1) {
                    Say "（按 $($installs[0].Source) 找到的这一份为准；另外还找到：）" "Yellow"
                    foreach ($other in ($installs | Select-Object -Skip 1)) { Say "    $($other.Dir)（$($other.Source)）" "Yellow" }
                    Say "  要更新别的那份，请设置 MUSEGADGET_DIR 后再运行。" "Yellow"
                }
                if (-not (Test-Writable $Dir)) {
                    Fail "$Dir 写不进去（可能需要管理员权限）。请用管理员身份打开 PowerShell 再运行这条命令，或用 MUSEGADGET_DIR 装到别的目录。"
                }
            }
        }
        while (-not $Dir) {
            $typed = Ask "安装到哪个目录？直接回车用默认 [$DefaultDir]，也可以输入别的盘，如 D:\MuseGadget"
            if (-not $typed.Trim()) { $typed = $DefaultDir }
            $Dir = Resolve-InstallDir $typed
            if (-not $Dir -and $State.Quiet) { Fail "默认目录 $DefaultDir 不能用。" }
        }

        $existing = $detected -or (Test-Installed $Dir) -or (Test-InstallLike $Dir)
        $oldVersion = ""
        if ($existing) {
            $oldVersion = Get-InstalledVersion $Dir
            $stateDir = Join-Path $env:LOCALAPPDATA 'MuseGadgetWin'
            $shownOld = if ($oldVersion) { $oldVersion } else { "未知（旧的手动安装）" }
            if ($detected) { Say "当前版本 $shownOld；配对、账号、自定义命令都在 $stateDir，不受影响。" }
            else { Say "$Dir 里已经装了 Muse Gadget $oldVersion，将就地更新（配对、账号、自定义命令都在 $stateDir，不受影响）。" "Cyan" }
        } elseif (@(Get-ChildItem -LiteralPath $Dir -Force -ErrorAction SilentlyContinue).Count -gt 0) {
            if ($State.Quiet) { Fail "$Dir 已有其他文件，不是 Muse Gadget 的安装目录。请换一个空目录（MUSEGADGET_DIR）。" }
            if (-not (Ask-YesNo "$Dir 已有其他文件，不像 Muse Gadget 的安装目录。仍然装到这里？[y/N]" $false)) {
                Fail "已取消，什么都没改。"
            }
        }

        # ---- 3. Find and download ----
        Say "正在查找最新版本..."
        $release = Find-Release
        $work = Join-Path ([IO.Path]::GetTempPath()) ("muse-gadget-install-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
        New-Item -ItemType Directory -Force -Path $work | Out-Null
        try {
            $zip = Join-Path $work $Asset
            if ($release.Tag) { Say "下载 $($release.Tag) ..." }
            else { Say "GitHub API 暂时连不上（可能是访问次数限制），直接下载最新版，跳过校验..." "Yellow" }
            try { Save-Url $release.Url $zip } catch { Fail "下载失败：$($release.Url)（$($_.Exception.Message)）" }

            $digest = $release.Digest
            if (-not $digest -and $release.Sums) {
                try {
                    $sumsFile = Join-Path $work "SHA256SUMS"
                    Save-Url $release.Sums $sumsFile
                    foreach ($line in [IO.File]::ReadAllLines($sumsFile)) {
                        $f = $line.Trim() -split "\s+"
                        if ($f.Count -ge 2 -and $f[1].TrimStart("*") -eq $Asset) { $digest = $f[0]; break }
                    }
                } catch {}
            }
            if ($digest) {
                $got = (Get-FileHash -Algorithm SHA256 -LiteralPath $zip).Hash
                if ($got -ine $digest) { Fail "下载的文件校验不对（sha256 不符），已停止，什么都没改。请重试。" }
                Say "校验通过。" "Green"
            }

            # ---- 4. Unpack aside and check ----
            $staging = Join-Path $work "new"
            try {
                Add-Type -AssemblyName System.IO.Compression.FileSystem
                [IO.Compression.ZipFile]::ExtractToDirectory($zip, $staging)
            } catch { Fail "压缩包有问题（$($_.Exception.Message)），已停止，什么都没改。" }
            foreach ($needed in @("windaemon.py", "musegadget\__init__.py", "Muse-Gadget.ps1", "requirements.txt")) {
                if (-not (Test-Path -LiteralPath (Join-Path $staging $needed))) { Fail "压缩包里缺少 $needed，已停止，什么都没改。" }
            }
            $newVersion = Get-InstalledVersion $staging
            $shownVersion = if ($newVersion) { "v$newVersion" } else { $release.Tag }
            if ($existing -and $newVersion -and $newVersion -eq $oldVersion) {
                Say "已经是最新版 $shownVersion，重新安装一遍（修复缺失或损坏的文件）。"
            }

            # ---- 5. Stop what runs from this folder ----
            $restartTask = $false
            if ($existing) { $restartTask = Stop-Running $Dir }

            # ---- 6. Copy in; remove only stale files in the program's own folders ----
            $base = (Get-Item -LiteralPath $staging).FullName.TrimEnd("\")
            $files = @(Get-ChildItem -LiteralPath $base -Recurse -File)
            $newSet = @{}
            foreach ($f in $files) { $newSet[$f.FullName.Substring($base.Length + 1).ToLower()] = $true }
            if ($existing) {
                foreach ($m in $Managed) {
                    $mdir = Join-Path $Dir $m
                    if (-not (Test-Path -LiteralPath $mdir)) { continue }
                    foreach ($old in @(Get-ChildItem -LiteralPath $mdir -Recurse -File -Force)) {
                        $rel = $old.FullName.Substring($Dir.Length + 1)
                        if ($rel -like "*\__pycache__\*" -or $newSet.ContainsKey($rel.ToLower())) { continue }
                        try { Remove-Item -LiteralPath $old.FullName -Force } catch {}
                    }
                }
            }
            foreach ($f in $files) {
                $rel = $f.FullName.Substring($base.Length + 1)
                if ($Keep -contains $f.Name.ToLower()) { continue }
                $target = Join-Path $Dir $rel
                $parent = Split-Path -Parent $target
                if (-not (Test-Path -LiteralPath $parent)) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
                try { Copy-WithRetry $f.FullName $target }
                catch { Fail "复制 $rel 失败（$($_.Exception.Message)）。关掉正在运行的 Muse Gadget 后再运行一次安装命令。" }
            }
            foreach ($exe in @(Get-ChildItem -LiteralPath $Dir -Filter *.exe -File -ErrorAction SilentlyContinue)) {
                try { Unblock-File -LiteralPath $exe.FullName } catch {}
            }
            Say "文件已装到 $Dir（版本 $shownVersion）。" "Green"
        } finally {
            try { Remove-Item -LiteralPath $work -Recurse -Force } catch {}
        }

        if ($restartTask) {
            try { Start-ScheduledTask -TaskName $TaskName; Say "开机自启任务已重新启动。" "Green" }
            catch { Say "开机自启任务没能启动，请在控制中心里启动守护进程。" "Yellow" }
        }
        elseif ($State.StoppedDaemon) {
            Say "之前手动运行的守护进程已停止，请在控制中心里重新启动它，新版本才生效。" "Yellow"
        }

        # ---- 7. Shortcuts ----
        $gui = Join-Path $Dir "Muse-Gadget-Gui.exe"
        $target = if (Test-Path -LiteralPath $gui) { $gui } else { Join-Path $Dir "Muse-Gadget.bat" }
        try {
            $startMenu = Join-Path ([Environment]::GetFolderPath("Programs")) "Muse Gadget.lnk"
            New-Shortcut $startMenu $target $Dir
            Say "已在开始菜单添加 Muse Gadget。" "Green"
        } catch { Say "开始菜单快捷方式没建成：$($_.Exception.Message)" "Yellow" }
        $desktop = [Environment]::GetFolderPath("Desktop")
        if ($desktop) {
            $desktopLink = Join-Path $desktop "Muse Gadget.lnk"
            if ((Test-Path -LiteralPath $desktopLink) -or (Ask-YesNo "要在桌面放一个快捷方式吗？[Y/n]" $true)) {
                try { New-Shortcut $desktopLink $target $Dir; Say "已在桌面添加 Muse Gadget。" "Green" }
                catch { Say "桌面快捷方式没建成：$($_.Exception.Message)" "Yellow" }
            }
        }

        Say ""
        Say "安装完成。以后从开始菜单打开 Muse Gadget；第一次使用请在控制中心里先配对，再开启开机自启。" "Cyan"

        # ---- 8. Open the control center ----
        if ($env:MUSEGADGET_NO_LAUNCH -ne "1") {
            Say "正在打开控制中心..."
            if ($target -like "*.exe") { Start-Process -FilePath $target -WorkingDirectory $Dir }
            else { Start-Process -FilePath $target -WorkingDirectory $Dir -WindowStyle Hidden }
        }
    } catch {
        Write-Host ""
        Write-Host ("安装没有完成：" + $_.Exception.Message) -ForegroundColor Red
    }
}
