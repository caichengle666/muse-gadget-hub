"""relay-worker/worker.js: the /files route file.download goes through.

The behaviour is exercised under plain Node (tests/relay_worker_check.mjs, a fake upstream
in place of fetch; skipped without Node 18+); the source checks below always run.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WORKER = ROOT / "relay-worker" / "worker.js"


def test_files_route_is_in_the_worker():
    source = WORKER.read_text(encoding="utf-8")
    assert 'const FILES_ORIGIN = "https://api.muse.ai";' in source
    assert 'const FILES_PREFIX = "/files/";' in source
    for header in ("range", "if-range", "if-none-match", "if-modified-since"):
        assert f'"{header}"' in source
    for header in ("content-length", "content-range", "accept-ranges", "etag", "last-modified",
                   "content-type", "content-disposition"):
        assert f'"{header}"' in source
    assert "cacheEverything: false" in source
    assert 'redirect: "manual"' in source
    assert "FILES_MAX_REDIRECTS = 5" in source
    # /files is answered before the optional RELAY_SECRET check; the other routes after it.
    assert source.index("filesRoute(request, url)") < source.index("const secret = env && env.RELAY_SECRET")
    assert re.search(r'"/api": "https://api.muse.ai"', source)


def test_files_route_matches_the_python_side():
    from musegadget import server_hosts
    source = WORKER.read_text(encoding="utf-8")
    assert f'FILES_ORIGIN = "{server_hosts.RELAYED_API}"' in source
    assert f'FILES_PREFIX = "{server_hosts.RELAY_FILES_PREFIX}/"' in source


def _node_major(node: str) -> int:
    try:
        out = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=20).stdout
        return int(out.strip().lstrip("v").split(".")[0])
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


def test_worker_behaviour_under_node(tmp_path):
    node = shutil.which("node")
    if not node or _node_major(node) < 18:
        pytest.skip("needs Node 18+ (fetch, Request, Response, ReadableStream built in)")
    module = tmp_path / "worker.mjs"
    module.write_text(WORKER.read_text(encoding="utf-8"), encoding="utf-8")
    run = subprocess.run([node, str(ROOT / "tests" / "relay_worker_check.mjs"), str(module)],
                         capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "FAIL" not in run.stdout
    assert run.stdout.count("ok ") >= 8
