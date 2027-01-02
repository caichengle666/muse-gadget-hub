<#
.SYNOPSIS
  Install login autostart for windaemon.py (Windows musegadget daemon).

.DESCRIPTION
  Creates a Task Scheduler task "MuseGadgetWin" that runs windaemon.py
  with pythonw.exe (no console window) every time the current user logs
  on, and restarts it if it exits. Runs in the user session (not
  Session 0), so PowerShell commands keep the logged-on user's identity
  and desktop access, same as running windaemon.py by hand.

  Before using -StartNow, stop any manually started windaemon.py with
  Ctrl+C first: two daemons with the same node id would fight over the
  Noise session.

  A proxy in proxy.txt next to windaemon.py is picked up by the daemon
  itself; -Proxy overrides it.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\install-autostart.ps1 -StartNow

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\install-autostart.ps1 -Proxy http://PROXY_HOST:PORT -StartNow

  Remove it again with uninstall-autostart.ps1.
#>
[CmdletBinding()]
param(
    [string]$Proxy = "",
    [switch]$StartNow,
    [switch]$Admin
)

$ErrorActionPreference = "Stop"
$TaskName = "MuseGadgetWin"
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Daemon = Join-Path $Here "windaemon.py"
if (-not (Test-Path $Daemon)) {
    throw "windaemon.py not found next to this script: $Daemon"
}

# pythonw.exe next to the python.exe on PATH, so no console window pops up.
$Python = (Get-Command python.exe -ErrorAction Stop).Source
$Pythonw = Join-Path (Split-Path -Parent $Python) "pythonw.exe"
if (-not (Test-Path $Pythonw)) { $Pythonw = $Python }

# The task has no console: never prompt for a token, log to windaemon.log.
# --autostart: with nothing paired the daemon exits 0 (RestartCount below only retries a
# task that fails to start, never one that ran and exited non-zero; MS-TSCH 2.5.4.2).
$DaemonArgs = "`"$Daemon`" --no-token-prompt --autostart"
if ($Proxy) { $DaemonArgs += " --proxy `"$Proxy`"" }
$Action = New-ScheduledTaskAction -Execute $Pythonw `
    -Argument $DaemonArgs -WorkingDirectory $Here
# Full DOMAIN\user name: a bare $env:USERNAME can resolve to the wrong account.
$UserId = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $UserId
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -MultipleInstances IgnoreNew -Hidden
$Principal = New-ScheduledTaskPrincipal -UserId $UserId `
    -LogonType Interactive -RunLevel $(if ($Admin) { "Highest" } else { "Limited" })

Register-ScheduledTask -TaskName $TaskName -Action $Action `
    -Trigger $Trigger -Settings $Settings -Principal $Principal `
    -Description "Windows musegadget daemon (windaemon.py)" `
    -Force | Out-Null

Write-Host "Autostart installed: task '$TaskName' runs at logon of $UserId"
Write-Host "  $Pythonw $DaemonArgs"
Write-Host "Logs: $env:LOCALAPPDATA\MuseGadgetWin\windaemon.log"
Write-Host "Remove with: powershell -ExecutionPolicy Bypass -File .\uninstall-autostart.ps1"

if ($StartNow) {
    Start-ScheduledTask -TaskName $TaskName
    Write-Host "Started now. Check the Muse app: the device should show online."
    Write-Host "If it does not, read windaemon.log (path above)."
}
