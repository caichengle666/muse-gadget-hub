"""Audit of the 2027-01-02 rounds (7b100a5..0bc4bc3): the low-risk fixes."""

import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "ios" / "App" / "Sources"


def read(p):
    return p.read_text(encoding="utf-8")


def test_geometry_report_never_touches_the_xctest_session_on_27_or_when_closed():
    """ScreenGeo.report rides on every screen.capture; 6a1a55a added legacy_event_transform,
    which called XCTRunnerDaemonSession.sharedSession (starts a session) on every capture,
    27+ included (cc91a79: no daemon-session reads in reports on 27+; eed194b: capture never
    touches XCTest)."""
    geo = read(SRC / "ScreenGeo.swift")
    line = geo[geo.index('"legacy_event_transform":'):]
    line = line[:line.index("NSNull(),") + len("NSNull(),")]
    assert "XCTSession.path == .legacy && MGXCT.sessionOpened()" in line
    assert line.index("MGXCT.sessionOpened()") < line.index("MGXCT.legacyEventTransform()")


def test_legacy_pulse_counts_automation_that_cannot_start_as_a_refusal():
    ops = read(SRC / "AgentOps.swift")
    body = ops[ops.index("static func xctPulse(_ order: [String])"):ops.index("static func xctPulseEvents(")]
    ready = body.index("XCTSession.shared.ready(.write)")
    counted = body.index("legacyPulseRefused += 1")
    assert ready < counted and "return .sent" not in body[ready:counted]
    assert "LegacyRules.stopPulses(" in body


def test_mac_ipair_list_runs_off_the_status_read():
    dash = read(ROOT / "macos" / "app" / "dashboard.py")
    read_fn = dash[dash.index("    def _read(self) -> None:"):dash.index("    def _ipair_refresh_bg(")]
    assert "self.ipair.refresh()" not in read_fn
    assert "threading.Thread(target=self._ipair_refresh_bg, daemon=True).start()" in read_fn


def test_mac_ipair_save_as_is_private_from_the_first_byte():
    dash = read(ROOT / "macos" / "app" / "dashboard.py")
    body = dash[dash.index("    def ipair_save_as("):dash.index("    def ipair_delete(")]
    assert "0o600)" in body and "shutil.copyfile" not in body
