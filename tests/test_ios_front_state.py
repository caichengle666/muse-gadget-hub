"""iOS ui.windows / ui.tree front_state (App Switcher etc.) comes only from reads already done."""
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "ios" / "App" / "Sources"


def test_front_state_uses_no_testmanagerd():
    text = (SRC / "FrontState.swift").read_text(encoding="utf-8")
    for banned in ("_XCT_", "daemonProxy", "daemonSession", "MGXCT.tree", "MGXCT.frontApp", "XCTSession", "await "):
        assert banned not in text, banned
    for key in ('"app_switcher"', '"home_screen"', '"lock_screen"', '"switcher_cards"', "SBSwitcherWindow", '"card:"',
                "多任务界面（App 切换器）在前台，不是某个 App；点卡片或上滑回到 App"):
        assert key in text, key


def test_ui_windows_and_tree_carry_front_state():
    text = (SRC / "CommandsMore.swift").read_text(encoding="utf-8")
    # legacy (<27) and modern (27+) ui.windows both add it; ui.tree adds it from its own nodes.
    assert text.count("p.merge(front) { _, b in b }") == 2
    assert text.count("await settledFront(") == 2
    assert "frontState(bundle: b, nodes: nodes)" in text


def test_capture_path_untouched():
    for name in ("ScreenGeo.swift", "ShotGrid.swift"):
        assert "frontState" not in (SRC / name).read_text(encoding="utf-8")


def test_keep_awake_volume_half_rule():
    text = (SRC / "AgentOps.swift").read_text(encoding="utf-8")
    assert "let order = (level.map { $0 <= 0.5 } ?? false) ? [up, down] : [down, up]" in text
    assert "Volume keeps down then up" not in text
    assert 'awakeInfo["volume_age_s"]' in text and 'awakeInfo["volume_error"]' in text
    assert "volumeObservation" not in text  # no per-loop observer dropped with the loop
    vw = (SRC / "VolumeWatch.swift").read_text(encoding="utf-8")
    # Apple: ambient sets mixWithOthers by itself; explicit only for playAndRecord/playback/multiRoute.
    assert "setCategory(.ambient, mode: .default, options: [])" in vw
    assert "outputVolume, options: [.new]" in vw


def test_keep_awake_volume_never_stale_in_background():
    vw = (SRC / "VolumeWatch.swift").read_text(encoding="utf-8")
    # one observer for the app's lifetime, started at launch
    assert "VolumeWatch.shared.start()" in (SRC / "MuseGadgetApp.swift").read_text(encoding="utf-8")
    assert "didEnterBackgroundNotification" in vw
    # a value from before backgrounding is not used: unknown, not stale
    assert "staleSince" in vw and "interruptionNotification" in vw
    assert 'known == nil ? "unknown" : "stale"' in vw
    # kept session: activated once, no deactivate per read (stale on iOS 18+, forums 799104)
    assert "try? s.setActive(false" not in vw and ".setActive(false, options" not in vw and "private func hold()" in vw
    ag = (SRC / "AgentOps.swift").read_text(encoding="utf-8")
    assert '"brightness_instead"' in ag and 'pulseEvent = "brightness"' in ag
    assert "cannot_start_playing" in vw
    # target: nonmixable other audio (Apple: most apps should use the hint), not isOtherAudioPlaying
    assert "secondaryAudioShouldBeSilencedHint ? \"media\" : \"ringer_or_media\"" in vw
    assert "isOtherAudioPlaying ?" not in vw and "isOtherAudioPlaying" not in (SRC / "AgentOps.swift").read_text(encoding="utf-8")


def test_ui_windows_reads_springboard_now_and_settles():
    text = (SRC / "FrontCheck.swift").read_text(encoding="utf-8")
    assert "MGXCT.tree(ofPid: pid, timeout: 4, depth: -1, maxChildren: 60" in text
    assert "lastSpringboardTree = (at: Date()" in text
    assert "AwakeGate.shared.lastRealInput" in text
    assert "Date().timeIntervalSince(start) < 2" in text
    for banned in ("_XCT_", "daemonProxy", "ScreenGeo", "takeShot", "mg_screenshot"):
        assert banned not in text, banned
    fs = (SRC / "FrontState.swift").read_text(encoding="utf-8")
    assert "Date().timeIntervalSince(t.at) < 1.5" in fs


def test_keep_awake_sent_pulse_not_counted_as_skipped():
    """A sent button's bridge answer carries {"skipped": 0} (keyboard path count):
    the outcome must be a typed enum, never a dictionary key."""
    ops = (SRC / "AgentOps.swift").read_text(encoding="utf-8")
    bridge = (SRC / "Bridge.swift").read_text(encoding="utf-8")
    assert 'r["skipped"] != nil' not in ops
    assert '?? ["skipped": true]' not in ops
    assert "static func pulse(_ names: [String]) -> AwakeGate.Pulse" in bridge
    for why in ("pulse_in_flight", "button_in_flight", "quiet_after_ai_key", "xctest_busy"):
        assert f'"{why}"' in ops, why
    assert 'awakeInfo["skip_reason"]' in ops
    assert 'awakeInfo["volume_target"]' in ops


def test_self_in_front_is_named_not_unknown():
    """Muse Gadget itself in front: frontApp leaves our pid out, so an empty list plus
    applicationState .active = this app (front_state app, front_state_by self), never SpringBoard."""
    m = (SRC / "MGXCT.m").read_text(encoding="utf-8")
    assert '@"self_active": @(selfListed)' in m
    more = (SRC / "CommandsMore.swift").read_text(encoding="utf-8")
    assert "static func selfInFront(listed: Bool) -> String?" in more
    assert "UIApplication.shared.applicationState == .active" in more
    assert '"how": "self"' in more
    # checked before escalating (no automation turned on for it), after it, and when only
    # SpringBoard is listed besides us (SpringBoard is always active).
    assert more.count("let mine = selfInFront(listed:") == 5   # + only view services besides SpringBoard
    assert '(r["bundle_id"] as? String) == "com.apple.springboard", let mine = selfInFront(listed: listedSelf)' in more
    i = more.index("let mine = selfInFront(listed:")
    assert i < more.index('await escalate("no active apps")')
    fs = (SRC / "FrontState.swift").read_text(encoding="utf-8")
    assert '["front_state": "app", "front_state_by": "self"]' in fs


def test_ui_app_switcher_uses_existing_drag_and_front_read():
    sw = (SRC / "AppSwitcher.swift").read_text(encoding="utf-8")
    # the proven gesture through input.touch's own path, then one slower retry
    assert 'await agentTouch(["action": "drag", "unit": "fraction"' in sw
    assert "[(2000, 1000), (2800, 1500)]" in sw
    assert "await settledFront(await frontmostBundle())" in sw
    for banned in ("_XCT_", "daemonProxy", "MGXCT.synth", "Bridge.strokes"):
        assert banned not in sw, banned
    assert "MGXCT.lockState() == 1" in sw and '"not_opened"' in sw
    for key in ('"attempts"', '"elapsed_ms"', '"opened"'):
        assert key in sw
    ag = (SRC / "AgentOps.swift").read_text(encoding="utf-8")
    assert 'd["ui.app_switcher"] = appSwitcherSpec' in ag
    assert 'case "ui.app_switcher": return await appSwitcher(params)' in ag
    acc = (SRC / "Accounts.swift").read_text(encoding="utf-8")
    assert '"ui.app_switcher"' in acc  # an action: control, force, human-input guard, outcome
    assert "`ui.app_switcher`" in (SRC / "Commands.swift").read_text(encoding="utf-8")


def test_lock_screen_first_and_view_services_are_never_the_app_in_front():
    """iPadOS 26.7.3 (2027-01-02): locked, XCTest still listed DockFolderViewService and
    ui.windows said front_state app. Lock state is checked before any app now, and a view
    service is never picked as the app in front."""
    fs = (SRC / "FrontState.swift").read_text(encoding="utf-8")
    body = fs[fs.index("static func frontState(bundle:"):]
    assert body.index("MGXCT.lockState() == 1") < body.index('guard bundle == "com.apple.springboard" else')
    assert body.index("MGXCT.lockState() == 1") < body.index('(lastFrontHow["confidence"] as? String) != "none"')
    assert "static func isViewService(" in fs and '"viewservice"' in fs
    more = (SRC / "CommandsMore.swift").read_text(encoding="utf-8")
    assert 'isViewService(b)' in more and '"view_service_only"' in more
    assert "!isViewService($0.1)" in more


def test_control_center_is_springboard_with_a_note():
    fs = (SRC / "FrontState.swift").read_text(encoding="utf-8")
    assert "static func systemOverlay(" in fs and '"control_center"' in fs
    assert "controlCenterNote" in fs and '"front_state": "springboard"' in fs
    fc = (SRC / "FrontCheck.swift").read_text(encoding="utf-8")
    assert "overlay: systemOverlay(nodes)" in fc
