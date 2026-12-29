# Example guard: copy guard.json and this file into %LOCALAPPDATA%\MuseGadgetWin
# and restart the daemon. Exit 0 = allow; exit 1 = refuse, the printed line is the reason.
# It catches mistakes, not a determined attacker: code can say the same thing many ways.
$req = [Console]::In.ReadToEnd() | ConvertFrom-Json
$p = $req.params

function Test-Dangerous([string]$text) {
    if ($text -match '(?i)(Format-Volume|Clear-Disk|Initialize-Disk|\bdiskpart\b|\bformat\s+[A-Za-z]:)') {
        return 'formatting or wiping a disk'
    }
    $delete = '(Remove-Item|\brm\b|\bdel\b|\brd\b|\brmdir\b|\berase\b|rmtree|os\.remove|os\.unlink|os\.rmdir|\.unlink\(|\.rmdir\()'
    $root = '([''"\s(]|^)[A-Za-z]:(\\{1,2}|/)?\*?([''"\s;|)]|$)'
    $system = '[A-Za-z]:(\\{1,2}|/)(Windows|Program Files|Program Files \(x86\)|ProgramData)(\\|/|[''"\s)]|$)'
    if ($text -match "(?i)$delete.*($root|$system)") {
        return 'deleting a drive root or a system folder'
    }
    $critical = '(?i)\b(csrss|lsass|winlogon|wininit|smss|services|svchost|dwm)\b'
    if ($text -match '(?i)(Stop-Process|taskkill|\bkill\b|\bspps\b)' -and $text -match $critical) {
        return 'stopping a critical system process'
    }
    return ''
}

$why = ''
if ($req.command -eq 'system.run') { $why = Test-Dangerous ([string]$p.command) }
if ($req.command -eq 'code.run') { $why = Test-Dangerous ([string]$p.code) }
$target = if ($req.command -eq 'file.download') { [string]$p.dest } else { [string]$p.path }
if (($req.command -eq 'file.write' -or $req.command -eq 'file.download') -and
    $target -match '(?i)^[A-Za-z]:\\(Windows|Program Files|Program Files \(x86\))\\') {
    $why = 'writing into a system folder'
}
if ($why) {
    Write-Output $why
    exit 1
}
exit 0
