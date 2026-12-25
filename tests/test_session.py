import pytest

from musegadget.platforms.windows import session


@pytest.mark.parametrize("args, kind", [
    ((1, 1, 0, False), "console"),
    ((2, 1, 2, True), "rdp"),
    ((2, 1, None, True), "rdp"),
    ((1, 1, 2, True), "rdp"),          # console session reached over RDP
    ((3, 1, 0, False), "other"),
])
def test_session_kind(args, kind):
    assert session.session_kind(*args) == kind


def test_session_notes_say_why_gui_commands_fail():
    assert "disconnected" in session.session_note("rdp", "disconnected", None)
    assert "locked" in session.session_note("console", "active", True)
    assert "console" in session.session_note("rdp", "active", False)
    assert session.session_note("console", "active", False) is None
    assert session.session_note("other", "active", False) is None


@pytest.mark.parametrize("value, want", [(None, True), ("1", True), ("0", False),
                                         ("off", False), ("FALSE", False)])
def test_keep_awake_switch(value, want):
    environ = {} if value is None else {session.KEEP_AWAKE_ENV: value}
    assert session.keep_awake_wanted(environ) is want


def test_off_windows_nothing_is_claimed():
    if session.os.name == "nt":
        pytest.skip("Windows")
    assert session.keep_awake() is False and session.awake() is False
    assert session.facts(lambda: 3) == {}
