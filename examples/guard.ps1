# Example guard: copy guard.json and this file into %LOCALAPPDATA%\MuseGadgetWin
# and restart the daemon. Exit 0 = allow; exit 1 = refuse, the printed line is the reason.
# It catches mistakes, not a determined attacker: PowerShell can say the same thing many ways.
$req = [Console]::In.ReadToEnd() | ConvertFrom-Json
$p = $req.params

if ($req.command -eq 'system.run') {
    $cmd = [string]$p.command
    if ($cmd -match '(?i)(Format-Volume|Clear-Disk|Initialize-Disk|\bdiskpart\b|\bformat\s+[A-Za-z]:)') {
        Write-Output 'formatting or wiping a disk'
        exit 1
    }
    $delete = '(Remove-Item|\brm\b|\bdel\b|\brd\b|\brmdir\b|\berase\b)'
    $root = '([''"\s]|^)[A-Za-z]:\\?\*?([''"\s;|]|$)'
    $system = '[A-Za-z]:\\(Windows|Program Files|Program Files \(x86\)|ProgramData)(\\|[''"\s]|$)'
    if ($cmd -match "(?i)$delete.*($root|$system)") {
        Write-Output 'deleting a drive root or a system folder'
        exit 1
    }
    $critical = '(?i)\b(csrss|lsass|winlogon|wininit|smss|services|svchost|dwm)\b'
    if ($cmd -match '(?i)(Stop-Process|taskkill|\bkill\b|\bspps\b)' -and $cmd -match $critical) {
        Write-Output 'stopping a critical system process'
        exit 1
    }
}
if ($req.command -eq 'file.write') {
    if ([string]$p.path -match '(?i)^[A-Za-z]:\\(Windows|Program Files|Program Files \(x86\))\\') {
        Write-Output 'writing into a system folder'
        exit 1
    }
}
exit 0
