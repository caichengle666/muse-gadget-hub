from musegadget import chatview, msglog


def test_colour_matches_java_hashcode():
    # "main".hashCode() == 3343801 in Java; 3343801 % 8 == 1
    assert chatview.color_of("main") == chatview.COLORS[1]


def test_threads_unread_and_render(tmp_path, monkeypatch):
    monkeypatch.setenv("MUSEGADGET_STATE_DIR", str(tmp_path))
    msglog.use_dir(tmp_path)
    try:
        msglog.record("main", "dev1", True, from_label="龙王", to_label="小弟", body="你好")
        msglog.record("dev1", "main", False, error="offline", from_label="小弟", to_label="龙王", body="收到")
        entries = chatview.load(tmp_path)
        rows = chatview.threads(entries, {})
        assert rows[0][0] == chatview.ALL and rows[0][3] == 2
        assert len(rows) == 2 and rows[1][3] == 2
        text = chatview.render_thread(entries)
        assert "龙王" in text and "→ 小弟" in text and "✗ 未送达（offline）" in text
        assert text.index("你好") < text.index("收到")          # oldest at the top
        chatview.mark_seen(tmp_path, rows[1][0], max(e["seq"] for e in entries))
        assert chatview.threads(chatview.load(tmp_path), chatview.load_seen(tmp_path))[1][3] == 0
    finally:
        msglog.forget()
