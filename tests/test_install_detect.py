"""install.ps1 / install.sh: an existing install is found and updated in place."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PS1 = ROOT / "install.ps1"
SH = ROOT / "install.sh"


def _pwsh():
    for cand in (os.environ.get("MUSEGADGET_TEST_PWSH"), shutil.which("pwsh"), "/tmp/pwsh/pwsh"):
        if cand and Path(cand).is_file():
            return cand
    return None


PWSH = _pwsh()
needs_pwsh = pytest.mark.skipif(PWSH is None, reason="pwsh not installed")


def _make(path: Path, layout: str) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / "windaemon.py").write_text("# fake\n")
    if layout == "new":
        (path / "musegadget").mkdir(exist_ok=True)
        (path / "musegadget" / "__init__.py").write_text('__version__ = "0.2.16"\n')
    elif layout == "old":
        (path / "Muse-Gadget.ps1").write_text("# old menu\n")
    return path


# Loads only the detection functions out of install.ps1 (the script itself is one
# script block that installs), then replaces what reads the system with mocks.
HARNESS = r'''
$ErrorActionPreference = "Stop"
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:T_PS1, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw "parse errors: $($errors.Count)" }
$want = "Test-InstallLike","Get-NormalDir","Get-ScriptDirFromCommand","Get-RunningInstallDirs",
        "Get-ShortcutDirs","Get-AutostartInstallDirs","Get-ShortcutInstallDirs","Find-ExistingInstalls"
foreach ($f in $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true)) {
    if ($want -contains $f.Name) { . ([scriptblock]::Create($f.Extent.Text)) }
}
$TaskName = "MuseGadgetWin"
$Scen = Get-Content -Raw -LiteralPath $env:T_SCENARIO | ConvertFrom-Json
$DefaultDir = $Scen.default
function Get-CimInstance { if ($Scen.cim_throws) { throw "WMI broken" }; $Scen.procs }
function Get-Process { @($Scen.gui | ForEach-Object { [pscustomobject]@{ Path = $_ } }) }
function Get-ScheduledTask { if ($Scen.task) { [pscustomobject]@{ Actions = @([pscustomobject]@{ Arguments = $Scen.task.args; WorkingDirectory = $Scen.task.wd }) } } }
function Get-ShortcutInfo([string]$Path) { $null }
$out = @(Find-ExistingInstalls | ForEach-Object { [pscustomobject]@{ Dir = $_.Dir; Source = $_.Source } })
$cmd = @($Scen.commands | ForEach-Object { Get-ScriptDirFromCommand $_.text $_.wd })
[pscustomobject]@{ found = $out; commands = $cmd } | ConvertTo-Json -Depth 5 -Compress
'''


def _run_ps(tmp_path: Path, scenario: dict) -> dict:
    (tmp_path / "s.json").write_text(json.dumps(scenario), encoding="utf-8")
    (tmp_path / "h.ps1").write_text(HARNESS, encoding="utf-8")
    env = dict(os.environ, T_PS1=str(PS1), T_SCENARIO=str(tmp_path / "s.json"))
    r = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-File", str(tmp_path / "h.ps1")],
                       capture_output=True, text=True, encoding="utf-8", env=env, timeout=120)
    assert r.returncode == 0, r.stderr + r.stdout
    data = json.loads(r.stdout.strip().splitlines()[-1])
    found = data["found"]
    found = [found] if isinstance(found, dict) else (found or [])
    cmds = data["commands"]
    cmds = [cmds] if isinstance(cmds, str) else (cmds or [])
    return {"found": [(f["Dir"], f["Source"]) for f in found], "commands": cmds}


@needs_pwsh
def test_ps1_parses_cleanly():
    r = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-Command",
                        "$t=$null;$e=$null;[void][System.Management.Automation.Language.Parser]::ParseFile("
                        f"'{PS1}',[ref]$t,[ref]$e); $e.Count"], capture_output=True, text=True, timeout=120)
    assert r.stdout.strip() == "0", r.stdout + r.stderr


@needs_pwsh
def test_ps1_prefers_running_then_task_then_default(tmp_path):
    running = _make(tmp_path / "D 盘" / "winpair", "old")       # non-ASCII + space, old manual layout
    tasked = _make(tmp_path / "task install", "new")
    default = _make(tmp_path / "Programs" / "MuseGadget", "new")
    _ = (tmp_path / "half").mkdir() or (tmp_path / "half" / "windaemon.py").write_text("")
    scenario = {
        "default": str(default),
        "procs": [
            {"Name": "pythonw.exe", "CommandLine": None},                               # elevated daemon
            {"Name": "python.exe", "CommandLine": "python -m http.server"},
            {"Name": "python.exe", "CommandLine": f'"C:\\py\\python.exe" "{tmp_path / "half" / "windaemon.py"}"'},
            {"Name": "pythonw.exe", "CommandLine": f'"C:\\py\\pythonw.exe" "{running / "windaemon.py"}" --no-token-prompt'},
        ],
        "gui": [str(running / "Muse-Gadget-Gui.exe")],                                   # same folder: one entry
        "task": {"args": f'"{tasked / "windaemon.py"}" --no-token-prompt', "wd": str(tasked) + "/"},
        "commands": [],
    }
    got = _run_ps(tmp_path, scenario)["found"]
    assert got == [(str(running), "正在运行"), (str(tasked), "开机自启"), (str(default), "默认目录")]


@needs_pwsh
def test_ps1_survives_broken_sources_and_finds_task(tmp_path):
    tasked = _make(tmp_path / "安装", "new")
    scenario = {"default": str(tmp_path / "nothing-here"), "cim_throws": True, "procs": [], "gui": [],
                "task": {"args": "windaemon.py --no-token-prompt", "wd": str(tasked)},   # relative + workdir
                "commands": []}
    assert _run_ps(tmp_path, scenario)["found"] == [(str(tasked), "开机自启")]


@needs_pwsh
def test_ps1_fresh_machine_finds_nothing(tmp_path):
    scenario = {"default": str(tmp_path / "Programs" / "MuseGadget"), "procs": [], "gui": [], "task": None,
                "commands": []}
    assert _run_ps(tmp_path, scenario)["found"] == []


@needs_pwsh
def test_ps1_command_line_parsing(tmp_path):
    d = tmp_path / "a b"
    scenario = {"default": "", "procs": [], "gui": [], "task": None, "commands": [
        {"text": f'"/usr/bin/python3" "{d}/windaemon.py" --proxy x', "wd": ""},
        {"text": f"python3 '{d}/windaemon.py'", "wd": ""},
        {"text": "python windaemon.py", "wd": ""},
        {"text": "python windaemon.py", "wd": str(d)},
    ]}
    assert _run_ps(tmp_path, scenario)["commands"] == [str(d), str(d), "", str(d)]


def test_ps1_detection_text_present():
    text = PS1.read_text(encoding="utf-8")
    assert "检测到已安装在 $Dir，将原地更新" in text
    assert "Find-ExistingInstalls" in text and "MuseGadgetWin" in text


# ---------------------------------------------------------------- install.sh

def _sh_detect(tmp_path, unit=None, launcher=None, default=None):
    env = dict(os.environ, MUSEGADGET_UNIT_FILE=str(unit or tmp_path / "no.service"),
               MUSEGADGET_LAUNCHER=str(launcher or tmp_path / "no-launcher"),
               MUSEGADGET_DEFAULT_DIR=str(default or tmp_path / "no-default"),
               MUSEGADGET_DETECT_ONLY="1")
    r = subprocess.run(["bash", str(SH)], capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 0, r.stderr
    return [tuple(line.split("\t")) for line in r.stdout.splitlines() if line]


def test_sh_detects_unit_launcher_default(tmp_path):
    a = _make(tmp_path / "srv" / "单元", "new")
    b = _make(tmp_path / "launcher install", "new")
    c = _make(tmp_path / "opt", "new")
    unit = tmp_path / "muse-gadget.service"
    unit.write_text(f'[Service]\nExecStart="/x/.venv/bin/python" "{a}/windaemon.py" --no-token-prompt\n'
                    f"WorkingDirectory={a}\n")
    launcher = tmp_path / "muse-gadget"
    launcher.write_text(f'#!/bin/sh\n# muse-gadget launcher (install.sh)\nexec bash "{b}/muse-gadget.sh" "$@"\n')
    assert _sh_detect(tmp_path, unit, launcher, c) == [(str(a), "systemd"), (str(b), "launcher"), (str(c), "default")]


def test_sh_running_process_wins(tmp_path):
    a = _make(tmp_path / "跑着的", "old")
    b = _make(tmp_path / "unit", "new")
    unit = tmp_path / "u.service"
    unit.write_text(f"[Service]\nWorkingDirectory={b}\nExecStart=python3 windaemon.py\n")
    (a / "windaemon.py").write_text("import time\ntime.sleep(60)\n")
    p = subprocess.Popen(["python3", "windaemon.py", "--no-token-prompt"], cwd=a)    # relative: found via cwd
    try:
        import time
        time.sleep(0.3)
        got = _sh_detect(tmp_path, unit)
    finally:
        p.kill()
        p.wait()
    assert got[:2] == [(str(a), "running"), (str(b), "systemd")]
