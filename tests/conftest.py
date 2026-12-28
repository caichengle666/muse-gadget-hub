import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture
def state(tmp_path, monkeypatch):
    """An empty state dir, used by every config/identity call."""
    directory = tmp_path / "state"
    monkeypatch.setenv("MUSEGADGET_STATE_DIR", str(directory))
    monkeypatch.delenv("MUSEGADGET_SDK_TOKEN", raising=False)
    return directory


@pytest.fixture(autouse=True)
def windows_commands(monkeypatch):
    """Most tests exercise the Windows command set; Linux tests pass windows=False."""
    from musegadget import host
    monkeypatch.setattr(host, "WINDOWS", True)


@pytest.fixture(autouse=True)
def no_relay(monkeypatch):
    """No owner relay unless a test sets one (server_hosts keeps it process-wide)."""
    from musegadget import server_hosts
    monkeypatch.delenv(server_hosts.RELAY_ENV, raising=False)
    monkeypatch.setattr(server_hosts, "_relay", "")


@pytest.fixture(autouse=True)
def no_wayland_session():
    """Tests never drive the machine's own graphical session: no Wayland unless a test sets one."""
    from musegadget.platforms.linux.wayland import session as wsession
    wsession.set_for_tests(wsession.Session())
    yield
    wsession.forget()


@pytest.fixture(autouse=True)
def waitauth_open():
    """A test that runs a daemon's exit path cancels wait_auth process-wide; the next starts open."""
    from musegadget import waitauth
    waitauth.reopen()
    yield
    waitauth.reopen()
