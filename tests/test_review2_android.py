"""Source checks for the second Android review's fixes (the Kotlin side compiles in CI)."""
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "android/app/src/main/java/com/musegadget/hub"


def _src(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def test_app_start_setup_does_not_time_proxies():
    app = _src("App.kt")
    assert 'Py.call("setup", stateDir(this).absolutePath, Prefs.proxy(this), Prefs.relay(this).ifEmpty { null }, false)' in app


def test_capture_waits_for_a_frame_after_the_indicator_hid():
    proj = _src("ProjectionService.kt")
    cap = proj[proj.index("private fun capture()"):proj.index("fun screenshot(")]
    assert "Indicator.hiddenAtNanos" in cap and "FRESH_WAIT_MS" in cap and "latestAt < hidAt" in cap
    assert "image.timestamp" in proj
    assert "hiddenAtNanos = System.nanoTime()" in _src("Indicator.kt")


def test_frame_copy_honours_strides():
    proj = _src("ProjectionService.kt")
    conv = proj[proj.index("private fun toBitmap("):proj.index("private fun resize(")]
    assert "rowStride" in conv and "pixelStride" in conv and "buffer.remaining() >= rowStride * h" in conv


def test_pause_clears_mock_location():
    rules = _src("RulesActivity.kt")
    assert "DeviceExtras.locationClear" in rules


def test_rules_editor_keeps_unsaved_text():
    rules = _src("RulesActivity.kt")
    load = rules[rules.index("private fun loadRules("):rules.index("private fun saveRules(")]
    assert "loadedText" in load


def test_daemon_stops_through_the_foreground():
    daemon = _src("DaemonService.kt")
    start = daemon[daemon.index("override fun onStartCommand"):daemon.index("private fun initialState")]
    assert "stopSelf()" not in start and start.count("leaveForeground()") == 2
    leave = daemon[daemon.index("private fun leaveForeground"):daemon.index("companion object")]
    assert leave.index("startForeground(") < leave.index("stopSelf()")


def test_main_activity_python_off_the_main_thread():
    main = _src("MainActivity.kt")
    for call in ('change_token"', 'set_note"', 'save_device"', 'device")'):
        assert f'py({{ Py.call("{call}' in main, call
    assert 'val saved = try { Py.call("device") }' not in main
    confirm = main[main.index("private fun confirmExport(kind: String) {"):]
    assert confirm.index("py({") < confirm.index("}")
