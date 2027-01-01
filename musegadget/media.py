"""camera.list, camera.capture, camera.record and audio.record: the device's
camera and microphone.

Both are off until the owner turns them on (options.json ``camera.enabled`` and
``microphone.enabled``: the Windows control center, the Mac dashboard, the
Linux menu, the Android and iPhone apps). While one is in use the indicator
says so ("正在拍照" / "正在录像" / "正在录音"); one recording at a time.

- camera.capture takes one photo and returns it the way screen.capture does
  (held in memory as image_id by default, inline=true for data_b64, save_path
  for a file), so Muse looks at it the same way.
- camera.record records a video (with sound when the microphone is on) and
  audio.record records sound. The file is kept on the device (the newest
  ``KEEP_FILES`` in the state folder's ``media``, or save_path) and, by default,
  uploaded to Muse's files as ``gadget-data/camera/<name>`` so Muse can open it.
  camera.record also returns a few still frames as image_id, so Muse sees what
  was filmed without the video.

Windows, macOS and Linux record with ffmpeg (the imageio-ffmpeg package's own
copy, or ffmpeg on PATH; ``MUSEGADGET_FFMPEG`` names another): DirectShow on
Windows, AVFoundation on a Mac, V4L2 and PulseAudio/ALSA on Linux. Android
records in the app (Camera2, MediaRecorder) through the bridge. The iPhone app
has the same four commands in Swift (ios/App/Sources/Media.swift).
"""

from __future__ import annotations

import contextlib
import datetime
import io
import logging
import os
import re
import shutil
import subprocess
import threading

from musegadget import config, host, indicator, options, screen

log = logging.getLogger(__name__)

OPT_CAMERA = "camera.enabled"
OPT_MICROPHONE = "microphone.enabled"
DIR_NAME = "media"
KEEP_FILES = 20                 # recordings kept in the media folder; the oldest go first
UPLOAD_DIR = "gadget-data/camera"
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_VIDEO_S = 120
MAX_AUDIO_S = 300
DEFAULT_S = 10
DEFAULT_FRAMES = 3
MAX_FRAMES = 6
DEFAULT_FRAME_WIDTH = 640
VIDEO_MAX_WIDTH = 1280          # recorded video is scaled down to this width at most
WARMUP_S = 1.0                  # a webcam's first frames are dark while it adjusts
FFMPEG_ENV = "MUSEGADGET_FFMPEG"
FACINGS = ("front", "back", "external", "unknown")


class MediaError(Exception):
    """What went wrong, for Muse (no traceback)."""


_CAMERA = {"type": "string", "description": (
    "Which camera: its index from camera.list (0, 1...) or part of its name. Default: the first.")}
_MIC = {"type": "string", "description": (
    "Which microphone: its index from camera.list or part of its name. Default: the first.")}
_UPLOAD = {"type": "boolean", "description": (
    f"Upload the file to Muse's files as {UPLOAD_DIR}/<name> (default true; up to "
    f"{MAX_UPLOAD_BYTES // (1024 * 1024)} MB).")}
_SAVE = {"type": "string", "description": (
    "Absolute path on this device to write the file to. Default: the state folder's media "
    f"folder, which keeps the newest {KEEP_FILES}.")}
_OFF_NOTE = ("Off until the owner turns it on on the device (摄像头 / 麦克风 in the settings); "
             "refused with an error starting \"disabled:\" meanwhile.")

SPECS = {
    "camera.list": {
        "description": ("The device's cameras and microphones (index, name, facing), camera_available / "
                        "microphone_available (one was found), and whether the owner has turned the camera "
                        "and the microphone on (camera_enabled / microphone_enabled: the owner's switches "
                        "only). None found: note says why (none attached, or the system's permission)."),
        "required": {},
        "optional": {},
    },
    "camera.capture": {
        "description": ("Take a photo with the device's camera and return it like screen.capture: held "
                        "as image_id by default, data_b64 with inline=true, or a file with save_path; "
                        "camera.capture image_id=... returns a held photo or frame. " + _OFF_NOTE),
        "required": {},
        "optional": {
            "camera": _CAMERA,
            "max_width": {"type": "integer", "description": "Max picture width in pixels. Default 1280."},
            "quality": {"type": "integer", "description": "JPEG quality 10-95. Default 70."},
            "inline": screen.INLINE_SPEC,
            "image_id": screen.IMAGE_ID_SPEC,
            "keep": screen.KEEP_SPEC,
            "save_path": {"type": "string", "description": "Absolute path to write the JPEG to instead."},
        },
        "timeout_ms": 30_000,
    },
    "camera.record": {
        "description": ("Record a video with the device's camera, with sound when the microphone is on "
                        "(MP4). Returns the file (saved, bytes, seconds, width, height, audio), where Muse "
                        "can open it (uploaded) and a few still frames as image_id (camera.capture "
                        "image_id=... returns one). " + _OFF_NOTE),
        "required": {},
        "optional": {
            "seconds": {"type": "integer", "description": f"How long, 1-{MAX_VIDEO_S}. Default {DEFAULT_S}."},
            "camera": _CAMERA,
            "audio": {"type": "boolean", "description": (
                "Record sound too. Default: true when the microphone is on.")},
            "microphone": _MIC,
            "frames": {"type": "integer", "description": (
                f"Still frames to return, 0-{MAX_FRAMES}, evenly spread. Default {DEFAULT_FRAMES}.")},
            "frame_width": {"type": "integer", "description": f"Frame width in pixels. Default {DEFAULT_FRAME_WIDTH}."},
            "save_path": _SAVE,
            "upload": _UPLOAD,
        },
        "timeout_ms": (MAX_VIDEO_S + 90) * 1000,
    },
    "audio.record": {
        "description": ("Record sound with the device's microphone (M4A/AAC). Returns the file (saved, "
                        "bytes, seconds) and where Muse can open it (uploaded). " + _OFF_NOTE),
        "required": {},
        "optional": {
            "seconds": {"type": "integer", "description": f"How long, 1-{MAX_AUDIO_S}. Default {DEFAULT_S}."},
            "microphone": _MIC,
            "save_path": _SAVE,
            "upload": _UPLOAD,
        },
        "timeout_ms": (MAX_AUDIO_S + 90) * 1000,
    },
}

_busy = threading.Lock()


# --- shared rules ---------------------------------------------------------------------

def enabled(kind: str) -> bool:
    try:
        return options.flag(OPT_CAMERA if kind == "camera" else OPT_MICROPHONE)
    except Exception:
        return False


def require(kind: str) -> None:
    if enabled(kind):
        return
    what, where = ("camera", "摄像头") if kind == "camera" else ("microphone", "麦克风")
    raise MediaError(f"disabled: the {what} is off on this device; the owner turns it on in the "
                     f"device's settings ({where})")


def _int(params: dict, key: str, low: int, high: int, default: int) -> int:
    value = params.get(key)
    if value is None:
        return default
    if isinstance(value, bool):
        raise MediaError(f"{key} must be a number")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise MediaError(f"{key} must be a number") from None
    if not low <= number <= high:
        raise MediaError(f"{key} must be {low}-{high}")
    return number


def pick(devices: list[dict], wanted, what: str) -> dict:
    """The device ``wanted`` names (index, or part of its name); the first when None."""
    if not devices:
        raise MediaError(f"no {what} found on this device")
    if wanted is None or wanted == "":
        return devices[0]
    text = str(wanted).strip()
    if isinstance(wanted, int) and not isinstance(wanted, bool) or text.isdigit():
        index = int(text)
        for device in devices:
            if device["index"] == index:
                return device
    else:
        found = [d for d in devices if text.lower() in str(d["name"]).lower()]
        if len(found) == 1 or (found and found[0]["name"].lower() == text.lower()):
            return found[0]
        if len(found) > 1:
            raise MediaError(f"{wanted!r} matches several {what}s: "
                             + ", ".join(f"{d['index']} {d['name']}" for d in found))
    raise MediaError(f"no {what} {wanted!r}; there are: "
                     + ", ".join(f"{d['index']} {d['name']}" for d in devices))


def media_dir():
    path = config.state_dir() / DIR_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def output_path(params: dict, kind: str, ext: str) -> str:
    """save_path, or a new file in the media folder (older ones pruned)."""
    if params.get("save_path"):
        path = params["save_path"]
        if not isinstance(path, str) or not os.path.isabs(path):
            from musegadget import screen
            raise MediaError(screen.save_path_error())
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        return path
    folder = media_dir()
    prune(folder, KEEP_FILES - 1)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    path = folder / f"{kind}-{stamp}.{ext}"
    n = 1
    while path.exists():
        n += 1
        path = folder / f"{kind}-{stamp}-{n}.{ext}"
    return str(path)


def prune(folder, keep: int) -> list[str]:
    """Leave the newest ``keep`` recordings in ``folder``; the names removed."""
    try:
        files = [p for p in folder.iterdir() if p.is_file()
                 and p.name.split("-", 1)[0] in ("video", "audio")]
    except OSError:
        return []
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    gone = []
    for old in files[max(0, keep):]:
        with contextlib.suppress(OSError):
            old.unlink()
            gone.append(old.name)
    return gone


def upload(result: dict, path: str, mime: str, params: dict) -> dict:
    """Upload the recording to Muse's files unless upload=false: uploaded, or upload_error."""
    if params.get("upload") is False:
        return result
    try:
        size = os.path.getsize(path)
    except OSError as exc:
        result["upload_error"] = f"cannot read the file: {exc}"
        return result
    if size > MAX_UPLOAD_BYTES:
        result["upload_error"] = (f"not uploaded: {size} bytes is over "
                                  f"{MAX_UPLOAD_BYTES // (1024 * 1024)} MB")
        return result
    from musegadget import control, notify
    name = os.path.basename(path)
    target = f"{UPLOAD_DIR}/{name}"
    with open(path, "rb") as handle:
        data = handle.read()
    error = notify.upload_wait(target, data, name, mime, control.current())
    if error:
        result["upload_error"] = error
    else:
        result["uploaded"] = target
    return result


def encode(data: bytes, max_width: int, quality: int = screen.DEFAULT_QUALITY,
           max_bytes: int = screen.DEFAULT_MAX_BYTES) -> tuple[bytes, dict]:
    """A picture's bytes (PNG/JPEG) as a JPEG under max_bytes: (jpeg, width, height...)."""
    from PIL import Image
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except Exception as exc:
        raise MediaError(f"the picture could not be read: {type(exc).__name__}") from None
    jpeg, width, height, scale, used = screen.encode_jpeg_capped(image, max_width, quality, max_bytes)
    return jpeg, {"width": width, "height": height, "scale": round(scale, 6), "quality": used,
                  "source_width": image.size[0], "source_height": image.size[1]}


def hold_frames(frames: list[tuple[float, bytes, int, int]]) -> list[dict]:
    """Still frames (time, jpeg, width, height) held like captures: [{image_id, t_s, width, height}]."""
    out = []
    for t, jpeg, w, h in frames:
        image_id = screen.IMAGES.put(jpeg, {"format": "jpeg", "width": w, "height": h})
        out.append({"image_id": image_id, "t_s": round(t, 2), "width": w, "height": h})
    return out


def frame_times(seconds: float, count: int) -> list[float]:
    if count <= 0 or seconds <= 0:
        return []
    return [round((i + 0.5) * seconds / count, 2) for i in range(count)]


@contextlib.contextmanager
def in_use(text: str):
    """One recording at a time, and the indicator says what is being recorded."""
    if not _busy.acquire(blocking=False):
        raise MediaError("busy: the camera or microphone is already recording on this device")
    try:
        with indicator.busy(text):
            yield
    finally:
        _busy.release()


# --- ffmpeg (Windows, macOS, Linux) -----------------------------------------------------

_NO_WINDOW = 0x08000000


def ffmpeg_exe() -> str:
    named = os.environ.get(FFMPEG_ENV, "").strip()
    if named:
        if os.path.isfile(named):
            return named
        raise MediaError(f"{FFMPEG_ENV} names {named}, which does not exist")
    on_path = shutil.which("ffmpeg")
    if on_path and not host.WINDOWS and not host.MACOS:
        return on_path              # Linux: the distribution's ffmpeg has v4l2 and PulseAudio
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:
        if on_path:
            return on_path
        raise MediaError("ffmpeg is missing: install it (pip install imageio-ffmpeg, or the "
                         f"system's ffmpeg package) ({type(exc).__name__})") from None


def _run(argv: list[str], timeout: float, binary: bool = False) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
                              creationflags=_NO_WINDOW if host.WINDOWS else 0)
    except subprocess.TimeoutExpired:
        raise MediaError(f"ffmpeg did not finish within {timeout:.0f} s") from None
    except OSError as exc:
        raise MediaError(f"ffmpeg could not start: {exc}") from None


def _err(proc: subprocess.CompletedProcess) -> str:
    text = proc.stderr.decode("utf-8", errors="replace") if isinstance(proc.stderr, bytes) \
        else str(proc.stderr or "")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return " | ".join(lines[-4:])[:600] or f"exit code {proc.returncode}"


def parse_dshow(text: str) -> tuple[list[dict], list[dict]]:
    """ffmpeg -list_devices true -f dshow: the cameras and microphones (old and new layouts)."""
    videos, audios, mode = [], [], None
    for line in text.splitlines():
        if "DirectShow video devices" in line:
            mode = "video"
            continue
        if "DirectShow audio devices" in line:
            mode = "audio"
            continue
        if "Alternative name" in line or "[dshow" not in line:
            continue
        m = re.search(r'"([^"]+)"\s*(?:\((video|audio|none)\))?', line)
        if not m:
            continue
        kind = m.group(2) or mode
        target = videos if kind == "video" else audios if kind == "audio" else None
        if target is not None and all(d["name"] != m.group(1) for d in target):
            target.append({"index": len(target), "name": m.group(1), "facing": "unknown",
                           "dev": m.group(1)})
    for audio in audios:
        audio.pop("facing", None)
    return videos, audios


def parse_avfoundation(text: str) -> tuple[list[dict], list[dict]]:
    """ffmpeg -f avfoundation -list_devices true: cameras (screens left out) and microphones."""
    videos, audios, mode = [], [], None
    for line in text.splitlines():
        if "AVFoundation video devices" in line:
            mode = "video"
            continue
        if "AVFoundation audio devices" in line:
            mode = "audio"
            continue
        m = re.search(r"\]\s*\[(\d+)\]\s*(.+?)\s*$", line)
        if not m or mode is None:
            continue
        name = m.group(2)
        if mode == "video":
            if name.lower().startswith("capture screen"):
                continue
            facing = "front" if re.search(r"facetime|built-in|内建", name, re.I) else "external"
            videos.append({"index": len(videos), "name": name, "facing": facing, "dev": m.group(1)})
        else:
            audios.append({"index": len(audios), "name": name, "dev": m.group(1)})
    return videos, audios


def linux_cameras(root: str = "/sys/class/video4linux") -> list[dict]:
    """V4L2 capture nodes: one per camera (index 0 of each device; metadata nodes left out)."""
    found = []
    try:
        names = os.listdir(root)
    except OSError:
        return []
    for entry in sorted(names, key=lambda n: int(re.sub(r"\D", "", n) or 0)):
        if not entry.startswith("video"):
            continue
        base = os.path.join(root, entry)
        try:
            with open(os.path.join(base, "index"), encoding="utf-8") as handle:
                if handle.read().strip() not in ("", "0"):
                    continue
        except OSError:
            pass
        try:
            with open(os.path.join(base, "name"), encoding="utf-8") as handle:
                name = handle.read().strip() or entry
        except OSError:
            name = entry
        found.append({"index": len(found), "name": name, "facing": "external", "dev": f"/dev/{entry}"})
    return found


def parse_pactl(text: str) -> list[dict]:
    """pactl list short sources: microphones (monitors of outputs left out)."""
    found = []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and not parts[1].endswith(".monitor"):
            found.append({"index": len(found), "name": parts[1], "dev": ("pulse", parts[1])})
    return found


def _linux_mics(ffmpeg: str) -> list[dict]:
    if shutil.which("pactl") and _has_format(ffmpeg, "pulse"):
        try:
            proc = subprocess.run(["pactl", "list", "short", "sources"], capture_output=True,
                                  text=True, timeout=10)
            mics = parse_pactl(proc.stdout)
            if mics:
                return mics
        except (OSError, subprocess.TimeoutExpired):
            pass
    if _has_format(ffmpeg, "alsa"):
        return [{"index": 0, "name": "default", "dev": ("alsa", "default")}]
    return []


_formats: dict = {}


def _has_format(ffmpeg: str, name: str) -> bool:
    if ffmpeg not in _formats:
        try:
            proc = _run([ffmpeg, "-hide_banner", "-devices"], 15)
            text = proc.stdout.decode("utf-8", errors="replace")
        except MediaError:
            text = ""
        _formats[ffmpeg] = {m.group(1) for m in re.finditer(r"^\s*D\S*\s+(\S+)", text, re.M)}
    return name in _formats[ffmpeg]


_encoders: dict = {}


def _video_codec(ffmpeg: str) -> list[str]:
    if ffmpeg not in _encoders:
        try:
            proc = _run([ffmpeg, "-hide_banner", "-encoders"], 15)
            _encoders[ffmpeg] = "libx264" in proc.stdout.decode("utf-8", errors="replace")
        except MediaError:
            _encoders[ffmpeg] = False
    if _encoders[ffmpeg]:
        return ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p"]
    return ["-c:v", "mpeg4", "-q:v", "5"]


def desktop_devices(ffmpeg: str | None = None) -> tuple[list[dict], list[dict]]:
    ffmpeg = ffmpeg or ffmpeg_exe()
    if host.WINDOWS:
        proc = _run([ffmpeg, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"], 20)
        return parse_dshow(_text(proc))
    if host.MACOS:
        proc = _run([ffmpeg, "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""], 20)
        return parse_avfoundation(_text(proc))
    return linux_cameras(), _linux_mics(ffmpeg)


def _text(proc: subprocess.CompletedProcess) -> str:
    return (proc.stderr or b"").decode("utf-8", errors="replace") + \
        (proc.stdout or b"").decode("utf-8", errors="replace")


def input_args(camera: dict | None, mic: dict | None, mac_fps: str = "30") -> list[str]:
    """ffmpeg's input options for this camera and/or microphone on this OS."""
    if host.WINDOWS:
        parts = []
        if camera:
            parts.append(f"video={camera['dev']}")
        if mic:
            parts.append(f"audio={mic['dev']}")
        return ["-f", "dshow", "-rtbufsize", "100M", "-i", ":".join(parts)]
    if host.MACOS:
        video = camera["dev"] if camera else "none"
        audio = mic["dev"] if mic else "none"
        args = ["-f", "avfoundation"]
        if camera:
            args += ["-framerate", mac_fps]
        return args + ["-i", f"{video}:{audio}"]
    args = []
    if camera:
        args += ["-f", "v4l2", "-i", camera["dev"]]
    if mic:
        fmt, name = mic["dev"]
        args += ["-f", fmt, "-i", name]
    return args


def _mac_fps(stderr: str) -> str | None:
    """A frame rate the camera says it supports (AVFoundation's 'Supported modes')."""
    m = re.search(r"@\[(\d+(?:\.\d+)?)\s+\d+(?:\.\d+)?\]fps", stderr)
    return m.group(1) if m else None


def _ffmpeg_capture(build, timeout: float) -> subprocess.CompletedProcess:
    """Run ffmpeg; on a Mac whose camera refuses 30 fps, once more at a rate it lists."""
    proc = _run(build("30"), timeout)
    if proc.returncode != 0 and host.MACOS:
        fps = _mac_fps(_err_full(proc))
        if fps and fps != "30":
            proc = _run(build(fps), timeout)
    return proc


def _err_full(proc) -> str:
    return (proc.stderr or b"").decode("utf-8", errors="replace")


def probe(ffmpeg: str, path: str) -> dict:
    """Duration, size and sound of a recorded file, from ffmpeg -i."""
    proc = _run([ffmpeg, "-hide_banner", "-i", path], 20)
    return parse_probe(_err_full(proc))


def parse_probe(text: str) -> dict:
    out: dict = {}
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if m:
        out["seconds"] = round(int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)), 2)
    m = re.search(r"Video:.*?\b(\d{2,5})x(\d{2,5})\b", text)
    if m:
        out["width"], out["height"] = int(m.group(1)), int(m.group(2))
    out["audio"] = bool(re.search(r"Stream #.*Audio:", text))
    return out


class Desktop:
    """Windows, macOS and Linux through ffmpeg."""

    def devices(self) -> tuple[list[dict], list[dict]]:
        return desktop_devices()

    def photo(self, camera: dict, max_width: int, quality: int) -> tuple[bytes, dict]:
        ffmpeg = ffmpeg_exe()

        def build(fps):
            return [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
                    *input_args(camera, None, fps), "-ss", str(WARMUP_S), "-frames:v", "1",
                    "-f", "image2pipe", "-c:v", "png", "-"]
        proc = _ffmpeg_capture(build, 25)
        if proc.returncode != 0 or not proc.stdout:
            raise MediaError(f"the camera gave no picture: {_err(proc)}{_hint()}")
        return encode(proc.stdout, max_width, quality)

    def record_video(self, camera: dict, mic: dict | None, seconds: int, path: str) -> None:
        ffmpeg = ffmpeg_exe()

        def build(fps):
            split = not host.WINDOWS and not host.MACOS      # Linux: two inputs
            argv = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                    *input_args(camera, None if split else mic, fps)]
            if mic and split:
                argv += input_args(None, mic)
            argv += ["-t", str(seconds), "-vf", f"scale='min({VIDEO_MAX_WIDTH},iw)':-2",
                     *_video_codec(ffmpeg)]
            argv += ["-c:a", "aac", "-b:a", "128k"] if mic else ["-an"]
            return argv + ["-movflags", "+faststart", path]
        proc = _ffmpeg_capture(build, seconds + 60)
        if proc.returncode != 0 or not os.path.isfile(path):
            raise MediaError(f"the recording failed: {_err(proc)}{_hint()}")

    def record_audio(self, mic: dict, seconds: int, path: str) -> None:
        ffmpeg = ffmpeg_exe()
        argv = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                *input_args(None, mic), "-t", str(seconds), "-vn", "-c:a", "aac", "-b:a", "128k", path]
        proc = _run(argv, seconds + 60)
        if proc.returncode != 0 or not os.path.isfile(path):
            raise MediaError(f"the recording failed: {_err(proc)}{_hint()}")

    def info(self, path: str) -> dict:
        return probe(ffmpeg_exe(), path)

    def frames(self, path: str, times: list[float], width: int) -> list[tuple[float, bytes, int, int]]:
        ffmpeg = ffmpeg_exe()
        out = []
        for t in times:
            proc = _run([ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-ss", str(t),
                         "-i", path, "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"], 30)
            if proc.returncode == 0 and proc.stdout:
                try:
                    jpeg, meta = encode(proc.stdout, width)
                except MediaError as exc:
                    log.warning("frame at %.1f s: %s", t, exc)
                    continue
                out.append((t, jpeg, meta["width"], meta["height"]))
        return out


def _hint() -> str:
    if host.MACOS:
        return (" (if the Mac has not allowed it: System Settings > Privacy & Security > Camera / "
                "Microphone > Muse Gadget, then quit Muse Gadget completely and start it again)")
    if host.WINDOWS:
        return (" (Windows Settings > Privacy & security > Camera / Microphone: allow desktop apps; "
                "another program using the camera also stops it)")
    return " (is the camera in use by another program, and may this user open /dev/video*?)"


# --- Android (the app records; see Media.kt) -----------------------------------------------

class Android:
    def devices(self) -> tuple[list[dict], list[dict]]:
        from musegadget.platforms.android import droid
        answer = droid.call("camera_list")
        cams = [{"index": i, "name": c.get("name", ""), "facing": c.get("facing", "unknown"),
                 "dev": c.get("id")} for i, c in enumerate(answer.get("cameras") or [])]
        mics = [{"index": i, "name": m.get("name", ""), "dev": m.get("id")}
                for i, m in enumerate(answer.get("microphones") or [])]
        return cams, mics

    def photo(self, camera: dict, max_width: int, quality: int) -> tuple[bytes, dict]:
        """The app scales and encodes (no Pillow in the APK), as for screen.capture."""
        import base64
        from musegadget.platforms.android import droid
        answer = droid.call("camera_photo", camera=camera["dev"], max_width=max_width, quality=quality,
                            max_bytes=screen.DEFAULT_MAX_BYTES)
        jpeg = base64.b64decode(answer.pop("data_b64", "") or "")
        if not jpeg:
            raise MediaError("the camera gave no picture")
        return jpeg, {k: answer[k] for k in ("width", "height", "scale", "quality", "source_width",
                                              "source_height") if k in answer}

    def record_video(self, camera: dict, mic: dict | None, seconds: int, path: str) -> None:
        from musegadget.platforms.android import droid
        droid.call("camera_record", camera=camera["dev"], audio=mic is not None,
                   microphone=mic["dev"] if mic else None, seconds=seconds, path=path,
                   max_width=VIDEO_MAX_WIDTH, timeout_s=seconds + 60)

    def record_audio(self, mic: dict, seconds: int, path: str) -> None:
        from musegadget.platforms.android import droid
        droid.call("audio_record", microphone=mic["dev"], seconds=seconds, path=path,
                   timeout_s=seconds + 60)

    def info(self, path: str) -> dict:
        from musegadget.platforms.android import droid
        return droid.call("media_info", path=path)

    def frames(self, path: str, times: list[float], width: int) -> list[tuple[float, bytes, int, int]]:
        import base64
        from musegadget.platforms.android import droid
        answer = droid.call("video_frames", path=path, times=times, max_width=width,
                            quality=screen.DEFAULT_QUALITY, max_bytes=screen.DEFAULT_MAX_BYTES)
        return [(float(f.get("t_s", 0)), base64.b64decode(f.get("data_b64") or ""),
                 int(f.get("width", 0)), int(f.get("height", 0)))
                for f in answer.get("frames") or [] if f.get("data_b64")]


_backend = None


def backend():
    global _backend
    if _backend is None:
        _backend = Android() if host.ANDROID else Desktop()
    return _backend


def set_backend(value) -> None:
    """Tests: another backend (None goes back to this OS's)."""
    global _backend
    _backend = value


def _public(devices: list[dict]) -> list[dict]:
    return [{k: v for k, v in d.items() if k != "dev"} for d in devices]


# --- the commands -----------------------------------------------------------------------

PERMISSION_PATHS = {
    "macos": "System Settings > Privacy & Security > Camera / Microphone > Muse Gadget",
    "windows": "Windows Settings > Privacy & security > Camera / Microphone > allow desktop apps",
    "linux": "this user may open /dev/video* and the sound devices (groups video and audio)",
    "android": "Settings > Apps > Muse Gadget > Permissions > Camera / Microphone",
    "ios": "Settings > Privacy & Security > Camera / Microphone > Muse Gadget",
}


def empty_note(cameras: bool, microphones: bool, platform: str | None = None) -> str | None:
    """camera.list with no camera or no microphone: why that can be, the same words on
    every platform (the iOS app's Media.swift says the same)."""
    missing = [w for w, have in (("camera", cameras), ("microphone", microphones)) if not have]
    if not missing:
        return None
    what = " or ".join(missing)
    return (f"no {what} found: none attached, or the system has not allowed this program ("
            f"{PERMISSION_PATHS.get(platform or host.name(), PERMISSION_PATHS['linux'])}); "
            "camera_enabled / microphone_enabled are only the owner's switches here, not whether "
            "a device exists")


def camera_list(_params: dict) -> dict:
    out = {"camera_enabled": enabled("camera"), "microphone_enabled": enabled("microphone")}
    try:
        cams, mics = backend().devices()
    except MediaError as exc:
        out.update(cameras=[], microphones=[], camera_available=False, microphone_available=False,
                   note=f"{exc}; {empty_note(False, False)}")
        return out
    out.update(cameras=_public(cams), microphones=_public(mics),
               camera_available=bool(cams), microphone_available=bool(mics))
    note = empty_note(bool(cams), bool(mics))
    if note:
        out["note"] = note
    return out


def camera_capture(params: dict) -> dict:
    if params.get("image_id"):
        return screen.recall(params)
    require("camera")
    max_width = _int(params, "max_width", 160, screen.MAX_MAX_WIDTH, 1280)
    quality = _int(params, "quality", 10, 95, screen.DEFAULT_QUALITY)
    cams, _mics = backend().devices()
    camera = pick(cams, params.get("camera"), "camera")
    with in_use("正在拍照"):
        jpeg, meta = backend().photo(camera, max_width, quality)
    result = {"format": "jpeg", "bytes": len(jpeg), **meta, "camera": camera["name"]}
    try:
        return screen.deliver(result, jpeg, params)
    except (screen.ScreenError, OSError) as exc:
        raise MediaError(str(exc)) from None


def camera_record(params: dict) -> dict:
    require("camera")
    seconds = _int(params, "seconds", 1, MAX_VIDEO_S, DEFAULT_S)
    count = _int(params, "frames", 0, MAX_FRAMES, DEFAULT_FRAMES)
    width = _int(params, "frame_width", 160, 1920, DEFAULT_FRAME_WIDTH)
    audio = params.get("audio")
    if audio is True:
        require("microphone")
    audio = enabled("microphone") if audio is None else bool(audio)
    cams, mics = backend().devices()
    camera = pick(cams, params.get("camera"), "camera")
    mic = pick(mics, params.get("microphone"), "microphone") if audio else None
    path = output_path(params, "video", "mp4")
    with in_use(f"正在录像（{seconds} 秒）"):
        backend().record_video(camera, mic, seconds, path)
    info = _info(path)
    result = {"format": "mp4", "saved": os.path.abspath(path), "bytes": os.path.getsize(path),
              "seconds": info.get("seconds", seconds), "audio": bool(info.get("audio", mic is not None)),
              "camera": camera["name"]}
    for key in ("width", "height"):
        if key in info:
            result[key] = info[key]
    if mic:
        result["microphone"] = mic["name"]
    if count:
        try:
            result["frames"] = hold_frames(backend().frames(path, frame_times(result["seconds"], count), width))
        except Exception as exc:        # the video is there; frames are extra
            result["frames"] = []
            result["frames_error"] = f"{type(exc).__name__}: {exc}"[:300]
    return upload(result, path, "video/mp4", params)


def audio_record(params: dict) -> dict:
    require("microphone")
    seconds = _int(params, "seconds", 1, MAX_AUDIO_S, DEFAULT_S)
    _cams, mics = backend().devices()
    mic = pick(mics, params.get("microphone"), "microphone")
    path = output_path(params, "audio", "m4a")
    with in_use(f"正在录音（{seconds} 秒）"):
        backend().record_audio(mic, seconds, path)
    info = _info(path)
    result = {"format": "m4a", "saved": os.path.abspath(path), "bytes": os.path.getsize(path),
              "seconds": info.get("seconds", seconds), "microphone": mic["name"]}
    return upload(result, path, "audio/mp4", params)


def _info(path: str) -> dict:
    try:
        return backend().info(path) or {}
    except Exception as exc:
        log.warning("could not read %s: %s", path, exc)
        return {}


OPERATIONS = {
    "camera.list": camera_list,
    "camera.capture": camera_capture,
    "camera.record": camera_record,
    "audio.record": audio_record,
}
