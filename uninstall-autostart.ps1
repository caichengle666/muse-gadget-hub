<#
.SYNOPSIS
  Remove the windaemon.py login autostart task ("MuseGadgetWin") and
  stop the daemon if the task is currently running it.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$TaskName = "MuseGadgetWin"

$Task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if (-not $Task) {
    Write-Host "Task '$TaskName' not found; nothing to remove."
    exit 0
}
if ($Task.State -eq "Running") {
    Stop-ScheduledTask -TaskName $TaskName
    Write-Host "Stopped running daemon."
}
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
Write-Host "Autostart removed. Pairing state in %LOCALAPPDATA%\MuseGadgetWin is untouched;"
Write-Host "run windaemon.py by hand whenever you want the PC online."
