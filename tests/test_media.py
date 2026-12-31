"""camera.* / audio.record (musegadget.media): parsing, the owner's switches, files, frames."""

from __future__ import annotations

import io
import os
import subprocess

import pytest

from musegadget import config, executor, indicator, media, options, screen


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setenv(config.STATE_DIR_ENV, str(tmp_path))
    options.reset_for_tests()
    yield tmp_path
    options.reset_for_tests()
    media.set_backend(None)


def _png(w=320, h=240, color=(200, 40, 40)) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "PNG")
    return buf.getvalue()


class Fake:
    def __init__(self):
        self.calls = []

    def devices(self):
        return ([{"index": 0, "name": "FaceTime HD Camera", "facing": "front", "dev": "0"},
                 {"index": 1, "name": "USB Cam", "facing": "external", "dev": "1"}],
                [{"index": 0, "name": "Built-in Microphone", "dev": "0"}])

    def photo(self, camera, max_width, quality):
        self.calls.append(("photo", camera["name"]))
        return media.encode(_png(1920, 1080), max_width, quality)

    def record_video(self, camera, mic, seconds, path):
        self.calls.append(("video", camera["name"], mic and mic["name"], seconds))
        with open(path, "wb") as f:
            f.write(b"mp4" * 10)

    def record_audio(self, mic, seconds, path):
        self.calls.append(("audio", mic["name"], seconds))
        with open(path, "wb") as f:
            f.write(b"m4a" * 10)

    def info(self, path):
        return {"seconds": 3.0, "width": 1280, "height": 720, "audio": path.endswith("mp4")}

    def frames(self, path, times, width):
        return [(t, media.encode(_png(), width)[0], 320, 240) for t in times]


def _on(camera=True, mic=True):
    options.set(media.OPT_CAMERA, camera)
    options.set(media.OPT_MICROPHONE, mic)


def test_registered_on_every_python_platform_with_the_same_spec():
    for kw in (dict(windows=True), dict(windows=False), dict(windows=False, desktop=True),
               dict(windows=False, desktop=True, macos=True), dict(windows=False, macos=True),
               dict(windows=False, android=True)):
        specs = executor.command_specs(**kw)
        handlers = executor.handlers(**kw)
        for name in media.OPERATIONS:
            assert specs[name] == media.SPECS[name], (kw, name)
            assert handlers[name] is media.OPERATIONS[name]


def test_off_by_default_and_refused_with_disabled():
    media.set_backend(Fake())
    assert options.flag(media.OPT_CAMERA) is False and options.flag(media.OPT_MICROPHONE) is False
    for run in (media.camera_capture, media.camera_record):
        with pytest.raises(media.MediaError, match="^disabled: the camera"):
            run({})
    with pytest.raises(media.MediaError, match="^disabled: the microphone"):
        media.audio_record({})
    listed = media.camera_list({})
    assert listed["camera_enabled"] is False and listed["microphone_enabled"] is False
    assert listed["cameras"][0] == {"index": 0, "name": "FaceTime HD Camera", "facing": "front"}
    assert "dev" not in listed["microphones"][0]


def test_capture_holds_the_photo_like_screen_capture():
    fake = Fake()
    media.set_backend(fake)
    _on(mic=False)
    out = media.camera_capture({"camera": "usb"})
    assert fake.calls == [("photo", "USB Cam")]
    assert out["camera"] == "USB Cam" and out["width"] == 1280 and out["source_width"] == 1920
    assert out["image_id"].startswith("cap-") and "data_b64" not in out
    back = screen.recall({"image_id": out["image_id"]})
    assert back["data_b64"] and back["width"] == 1280
    inline = media.camera_capture({"inline": True, "max_width": 640})
    assert inline["data_b64"] and inline["width"] == 640


def test_pick_by_index_name_and_errors():
    cams = Fake().devices()[0]
    assert media.pick(cams, None, "camera")["index"] == 0
    assert media.pick(cams, 1, "camera")["name"] == "USB Cam"
    assert media.pick(cams, "1", "camera")["name"] == "USB Cam"
    assert media.pick(cams, "facetime", "camera")["index"] == 0
    with pytest.raises(media.MediaError, match="no camera 'x'; there are: 0 FaceTime"):
        media.pick(cams, "x", "camera")
    with pytest.raises(media.MediaError, match="several"):
        media.pick(cams, "a", "camera")
    with pytest.raises(media.MediaError, match="no microphone found"):
        media.pick([], None, "microphone")


def test_record_video_with_sound_frames_and_no_upload(state):
    fake = Fake()
    media.set_backend(fake)
    _on()
    out = media.camera_record({"seconds": 3, "frames": 2, "upload": False})
    assert fake.calls == [("video", "FaceTime HD Camera", "Built-in Microphone", 3)]
    assert out["format"] == "mp4" and out["audio"] is True and out["width"] == 1280
    assert os.path.dirname(out["saved"]) == str(state / "media")
    assert [f["t_s"] for f in out["frames"]] == [0.75, 2.25]
    assert all(f["image_id"].startswith("cap-") for f in out["frames"])
    assert "uploaded" not in out and "upload_error" not in out


def test_record_video_without_microphone_and_audio_true_refused():
    fake = Fake()
    media.set_backend(fake)
    _on(mic=False)
    out = media.camera_record({"frames": 0, "upload": False})
    assert fake.calls[0][2] is None and "frames" not in out
    with pytest.raises(media.MediaError, match="disabled: the microphone"):
        media.camera_record({"audio": True})


def test_audio_record_uploads(monkeypatch):
    media.set_backend(Fake())
    _on(camera=False)
    sent = []
    from musegadget import notify
    monkeypatch.setattr(notify, "upload_wait",
                        lambda path, data, name, mime, account: sent.append((path, name, mime)) or "")
    out = media.audio_record({"seconds": 2})
    assert out["format"] == "m4a" and out["microphone"] == "Built-in Microphone"
    assert sent == [(out["uploaded"], os.path.basename(out["saved"]), "audio/mp4")]
    assert out["uploaded"].startswith("gadget-data/camera/audio-")
    monkeypatch.setattr(notify, "upload_wait", lambda *a: "not uploaded: not connected")
    assert media.audio_record({})["upload_error"] == "not uploaded: not connected"


def test_bad_params():
    media.set_backend(Fake())
    _on()
    for params in ({"seconds": 0}, {"seconds": 121}, {"seconds": "x"}, {"frames": 7}):
        with pytest.raises(media.MediaError):
            media.camera_record(params)
    with pytest.raises(media.MediaError, match="absolute"):
        media.audio_record({"save_path": "rel.m4a"})


def test_one_recording_at_a_time():
    media.set_backend(Fake())
    _on()
    with media.in_use("x"):
        with pytest.raises(media.MediaError, match="^busy"):
            media.camera_capture({})


def test_indicator_shows_while_recording(monkeypatch):
    shown = []

    class Backend:
        supported = True

        def show(self, text):
            shown.append(text)

        def hide(self):
            shown.append(None)

    ind = indicator.Indicator(backend_factory=lambda: Backend(), enabled=True)
    with ind.busy("正在录音（5 秒）"):
        assert shown == ["正在录音（5 秒）"]
    assert shown[-1] is None


def test_prune_keeps_the_newest(state):
    folder = state / "media"
    folder.mkdir()
    for i in range(5):
        p = folder / f"video-2026{i}.mp4"
        p.write_bytes(b"x")
        os.utime(p, (1000 + i, 1000 + i))
    (folder / "notes.txt").write_text("keep")
    gone = media.prune(folder, 2)
    assert sorted(gone) == ["video-20260.mp4", "video-20261.mp4", "video-20262.mp4"]
    assert (folder / "notes.txt").exists()


def test_parse_dshow_both_layouts():
    new = '''[dshow @ 0000] "HD Webcam" (video)
[dshow @ 0000]   Alternative name "@device_pnp_\\\\?\\usb"
[dshow @ 0000] "Microphone (Realtek(R) Audio)" (audio)
[dshow @ 0000]   Alternative name "@device_cm_{33D9}"'''
    v, a = media.parse_dshow(new)
    assert [d["name"] for d in v] == ["HD Webcam"] and [d["name"] for d in a] == ["Microphone (Realtek(R) Audio)"]
    old = '''[dshow @ 0001] DirectShow video devices (some may be both video and audio devices)
[dshow @ 0001]  "Integrated Camera"
[dshow @ 0001]     Alternative name "@device_pnp"
[dshow @ 0001] DirectShow audio devices
[dshow @ 0001]  "Mic Array"'''
    v, a = media.parse_dshow(old)
    assert v[0]["dev"] == "Integrated Camera" and a[0] == {"index": 0, "name": "Mic Array", "dev": "Mic Array"}


def test_parse_avfoundation_leaves_screens_out():
    text = '''[AVFoundation indev @ 0x7f] AVFoundation video devices:
[AVFoundation indev @ 0x7f] [0] FaceTime HD Camera
[AVFoundation indev @ 0x7f] [1] Capture screen 0
[AVFoundation indev @ 0x7f] [2] iPhone Camera
[AVFoundation indev @ 0x7f] AVFoundation audio devices:
[AVFoundation indev @ 0x7f] [0] MacBook Pro Microphone'''
    v, a = media.parse_avfoundation(text)
    assert [(d["index"], d["name"], d["dev"], d["facing"]) for d in v] == [
        (0, "FaceTime HD Camera", "0", "front"), (1, "iPhone Camera", "2", "external")]
    assert a == [{"index": 0, "name": "MacBook Pro Microphone", "dev": "0"}]
    assert media._mac_fps("Supported modes:\n  1280x720@[15.000000 15.000000]fps") == "15.000000"


def test_linux_devices(tmp_path):
    for node, name, index in (("video0", "Integrated Webcam", "0"), ("video1", "Integrated Webcam", "1"),
                              ("video2", "USB Cam", "0")):
        (tmp_path / node).mkdir()
        (tmp_path / node / "name").write_text(name + "\n")
        (tmp_path / node / "index").write_text(index)
    cams = media.linux_cameras(str(tmp_path))
    assert [(c["name"], c["dev"]) for c in cams] == [("Integrated Webcam", "/dev/video0"), ("USB Cam", "/dev/video2")]
    mics = media.parse_pactl("1\talsa_output.pci.monitor\tmodule\n2\talsa_input.pci-0000.analog-stereo\tm\n")
    assert mics == [{"index": 0, "name": "alsa_input.pci-0000.analog-stereo",
                     "dev": ("pulse", "alsa_input.pci-0000.analog-stereo")}]


def test_input_args_per_os(monkeypatch):
    cam = {"dev": "HD Webcam"}
    mic = {"dev": "Mic"}
    monkeypatch.setattr(media.host, "WINDOWS", True)
    monkeypatch.setattr(media.host, "MACOS", False)
    assert media.input_args(cam, mic)[-1] == "video=HD Webcam:audio=Mic"
    monkeypatch.setattr(media.host, "WINDOWS", False)
    monkeypatch.setattr(media.host, "MACOS", True)
    assert media.input_args({"dev": "0"}, {"dev": "1"}, "15") == ["-f", "avfoundation", "-framerate", "15", "-i", "0:1"]
    assert media.input_args(None, {"dev": "1"}) == ["-f", "avfoundation", "-i", "none:1"]
    monkeypatch.setattr(media.host, "MACOS", False)
    assert media.input_args({"dev": "/dev/video0"}, {"dev": ("pulse", "src")}) == [
        "-f", "v4l2", "-i", "/dev/video0", "-f", "pulse", "-i", "src"]


def test_parse_probe():
    text = ("  Duration: 00:00:10.03, start: 0.000000, bitrate: 900 kb/s\n"
            "  Stream #0:0(und): Video: h264 (High), yuv420p, 1280x720 [SAR 1:1], 30 fps\n"
            "  Stream #0:1(und): Audio: aac (LC), 48000 Hz, stereo\n")
    assert media.parse_probe(text) == {"seconds": 10.03, "width": 1280, "height": 720, "audio": True}


def _ffmpeg():
    try:
        return media.ffmpeg_exe()
    except media.MediaError:
        return None


@pytest.mark.skipif(_ffmpeg() is None, reason="no ffmpeg")
def test_desktop_pipeline_with_a_test_source(monkeypatch, state):
    """The real ffmpeg path, with lavfi's test pattern and tone in place of a camera."""
    def fake_input(camera, mic, mac_fps="30"):
        args = []
        if camera:
            args += ["-f", "lavfi", "-i", "testsrc=size=640x480:rate=15"]
        if mic:
            args += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100"]
        return args
    monkeypatch.setattr(media, "input_args", fake_input)
    monkeypatch.setattr(media.host, "WINDOWS", False)
    monkeypatch.setattr(media.host, "MACOS", False)
    desk = media.Desktop()
    monkeypatch.setattr(desk, "devices", lambda: ([{"index": 0, "name": "test", "facing": "external", "dev": "x"}],
                                                   [{"index": 0, "name": "tone", "dev": ("lavfi", "x")}]))
    media.set_backend(desk)
    _on()
    photo = media.camera_capture({"inline": True})
    assert photo["width"] == 640 and photo["data_b64"]
    video = media.camera_record({"seconds": 2, "frames": 2, "upload": False})
    assert video["width"] == 640 and video["audio"] is True and 1.5 <= video["seconds"] <= 2.6
    assert len(video["frames"]) == 2 and video["bytes"] > 1000
    audio = media.audio_record({"seconds": 1, "upload": False})
    assert audio["saved"].endswith(".m4a") and 0.5 <= audio["seconds"] <= 1.5
