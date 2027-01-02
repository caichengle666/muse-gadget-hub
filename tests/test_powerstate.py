from musegadget import powerstate


def test_android_reads_phone_info():
    assert powerstate.facts(False, True, {"low_power_mode": True}) == {
        "low_power_mode": True, "low_power_note": powerstate.ANDROID_NOTE}
    assert powerstate.facts(False, True, {"low_power_mode": False}) == {"low_power_mode": False}
    assert powerstate.facts(False, True, {}) == {"low_power_mode": None}
    assert powerstate.facts(False, True, None) == {"low_power_mode": None}


def test_windows_battery_saver(monkeypatch):
    monkeypatch.setattr(powerstate, "windows_battery_saver", lambda: True)
    assert powerstate.facts(True, False)["low_power_mode"] is True
    monkeypatch.setattr(powerstate, "windows_battery_saver", lambda: None)
    assert powerstate.facts(True, False) == {"low_power_mode": None}


def test_desktop_is_none_with_note():
    out = powerstate.facts(False, False)
    assert out["low_power_mode"] is None and "n/a" in out["low_power_note"]


def test_windows_reader_is_safe_off_windows():
    assert powerstate.windows_battery_saver() in (None, True, False)


def test_health_has_the_key(monkeypatch):
    from musegadget import executor
    h = executor.device_health(windows=False)
    assert "low_power_mode" in h


def test_kotlin_reports_power_save():
    from pathlib import Path
    kt = (Path(__file__).resolve().parents[1] / "android/app/src/main/java/com/musegadget/hub/Phone.kt").read_text(encoding="utf-8")
    assert '.put("low_power_mode", (c.getSystemService(Context.POWER_SERVICE) as PowerManager).isPowerSaveMode)' in kt
