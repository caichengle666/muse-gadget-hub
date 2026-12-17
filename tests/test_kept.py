import json
import time

import pytest

from musegadget import kept, triggers
from musegadget.triggers import TriggerError


class Script:
    """Hits from a list, then False; ``fail`` checks raise first."""
    rebases = False

    def __init__(self, hits=(), fail=0):
        self.hits, self.fail = list(hits), fail

    def check(self):
        if self.fail:
            self.fail -= 1
            raise OSError("screen locked")
        return (self.hits.pop(0) if self.hits else False), (1, 2), {}

    def summary(self):
        return {"script": True}


class Runner:
    released = []

    def run(self, steps, match=None, stop=None):
        return len(steps)

    def release(self):
        return []


@pytest.fixture(autouse=True)
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("MUSEGADGET_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(triggers.raw_input, "_require_windows", lambda: None)
    monkeypatch.setattr(triggers.sequence, "Runner", Runner)
    monkeypatch.setattr(kept, "RETRY_S", 0.05)
    made = []

    def make(params):
        condition = made.pop(0) if made else Script()
        if params.get("when") == "missing":
            raise TriggerError("window not found")
        return condition
    monkeypatch.setattr(triggers, "make_condition", make)
    kept._closed = False
    yield made
    triggers.stop_all()
    kept._failures.clear()
    triggers._triggers.clear()


def saved(tmp_path):
    return json.loads((tmp_path / kept.FILE).read_text(encoding="utf-8"))["triggers"]


def wait_for(test, seconds=3):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if test():
            return True
        time.sleep(0.02)
    return False


def test_kept_trigger_is_saved_has_no_limit_and_stop_forgets_it(tmp_path):
    status = triggers.start({"when": "window", "keep": True, "interval_ms": 20,
                             "duration_ms": 100, "wait": False, "notify": "x"})
    assert status["id"] == "k1" and status["kept"] and status["state"] == "running"
    entry = saved(tmp_path)[0]
    assert entry["id"] == "k1" and entry["params"]["notify"] == "x" and "wait" not in entry["params"]
    time.sleep(0.3)                                  # past duration_ms: still running
    assert triggers.list_triggers({"id": "k1"})["running"] == 1
    triggers.stop({"id": "k1"})
    assert saved(tmp_path) == []


def test_shutdown_keeps_it_and_restore_starts_the_same_id(tmp_path):
    triggers.start({"when": "window", "keep": True, "interval_ms": 20})
    triggers.stop_all()
    assert [e["id"] for e in saved(tmp_path)] == ["k1"]
    triggers._triggers.clear()
    assert kept.restore() == 1
    found = triggers.list_triggers({})["triggers"]
    assert [(t["id"], t["state"]) for t in found] == [("k1", "running")]


def test_max_fires_ends_it_for_good(tmp_path, setup):
    setup.append(Script([True]))
    triggers.start({"when": "window", "keep": True, "interval_ms": 20, "max_fires": 1})
    assert wait_for(lambda: saved(tmp_path) == [])


def test_cannot_start_waits_and_retries_until_stopped(tmp_path):
    kept.remember("k3", {"when": "missing"}, None)
    kept.restore()
    pending = triggers.list_triggers({})["waiting"]
    assert pending[0]["id"] == "k3" and pending[0]["last_error"] == "window not found"
    time.sleep(0.2)                                  # retried, still waiting
    assert kept.waiting_ids() == ["k3"] and kept._failures["k3"] >= 2
    out = triggers.stop({"id": "k3"})
    assert out["stopped"][0]["state"] == "stopped" and saved(tmp_path) == []


def test_failure_while_running_starts_it_again(tmp_path, setup, monkeypatch):
    monkeypatch.setattr(triggers, "MAX_CHECK_ERRORS", 2)
    setup.append(Script(fail=5))
    triggers.start({"when": "window", "keep": True, "interval_ms": 20})
    assert wait_for(lambda: any(t.state == "running" and t is not None and t.checks
                                for t in triggers._triggers.values()))
    assert [e["id"] for e in saved(tmp_path)] == ["k1"]


def test_keep_with_wait_is_refused():
    with pytest.raises(TriggerError, match="keep"):
        triggers.start({"when": "window", "keep": True, "wait": True})
