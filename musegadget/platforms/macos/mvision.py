"""screen.ocr on a Mac with Apple's own text recognition (Vision,
VNRecognizeTextRequest): no models to download, Chinese and English, fast on
Apple silicon and Intel alike.

It reads the picture the Gadget itself captured (mscreen, the same pixels as
screen.capture), never ``screencapture``: a command-line tool started by the
daemon has no Screen Recording permission of its own, so its shots show the
menu bar and black windows.

``read(image)`` returns ocr.build_lines' input in the image's pixels:
``[(line text, score, [(word, (x, y, w, h), score), ...]), ...]``; a word is a
Latin word or one CJK character, each with its own box, so a click on a found
word lands on it.
"""

from __future__ import annotations

import io
import re
import threading

from musegadget.platforms.macos import macsession
from musegadget.platforms.macos.macsession import MacError

LANGUAGES = ("zh-Hans", "zh-Hant", "en-US")
MAX_WORD_BOXES = 80          # longer lines keep one box for the whole line
_TOKEN = re.compile(r"[\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef\u3000-\u303f]|[^\s\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef\u3000-\u303f]+")
_lock = threading.Lock()


def available() -> bool:
    try:
        import Vision
    except ImportError:
        return False
    return hasattr(Vision, "VNRecognizeTextRequest")


_supported: list | None = None


def languages() -> list[str]:
    """The ones of LANGUAGES this Mac's Vision really recognizes (asked once).

    Older systems (macOS 12 among them) answer with English and European languages
    only; setRecognitionLanguages_ then quietly falls back to English, so Chinese is
    not claimed unless Vision lists it."""
    global _supported
    if _supported is not None:
        return list(_supported)
    found: list[str] = []
    try:
        Vision, _Foundation = _vision()
        request = Vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        if hasattr(request, "supportedRecognitionLanguagesAndReturnError_"):
            listed, _err = request.supportedRecognitionLanguagesAndReturnError_(None)
        else:
            listed, _err = Vision.VNRecognizeTextRequest.supportedRecognitionLanguagesForTextRecognitionLevel_revision_error_(
                Vision.VNRequestTextRecognitionLevelAccurate, Vision.VNRecognizeTextRequestRevision1, None)
        listed = {str(x) for x in (listed or [])}
        found = [lang for lang in LANGUAGES if lang in listed] or ["en-US"]
    except Exception:
        found = list(LANGUAGES)     # Vision would not say: ask for all, as before
    _supported = found
    return list(_supported)


def _vision():
    try:
        import Foundation
        import Vision
    except ImportError:
        raise MacError("native OCR needs pyobjc-framework-Vision (macOS 10.15 or later)") from None
    return Vision, Foundation


def _box(bounding, width: int, height: int) -> tuple[float, float, float, float]:
    """Vision's normalised rectangle (origin bottom left) -> image pixels (origin top left)."""
    (x, y), (w, h) = bounding
    return x * width, (1.0 - y - h) * height, w * width, h * height


def _rect(observation):
    r = observation.boundingBox()
    try:
        return (r.origin.x, r.origin.y), (r.size.width, r.size.height)
    except AttributeError:
        return r


def _words(candidate, text: str, line_box, width: int, height: int, score: float, Foundation) -> list:
    tokens = [(m.group(0), m.start(), m.end()) for m in _TOKEN.finditer(text)]
    if len(tokens) <= 1 or len(tokens) > MAX_WORD_BOXES:
        return [(text, line_box, score)]
    out = []
    for token, start, end in tokens:
        try:
            found, _err = candidate.boundingBoxForRange_error_(Foundation.NSMakeRange(start, end - start), None)
        except Exception:
            found = None
        if found is None:
            return [(text, line_box, score)]
        out.append((token, _box(_rect(found), width, height), score))
    return out


@macsession.pooled
def read(image, languages=None) -> list[tuple]:
    """Recognize the text in a Pillow image (accurate level, language correction on)."""
    Vision, Foundation = _vision()
    if languages is None:
        languages = globals()["languages"]()
    width, height = image.size
    buf = io.BytesIO()
    image.convert("RGB").save(buf, format="PNG")
    raw = buf.getvalue()
    data = Foundation.NSData.dataWithBytes_length_(raw, len(raw))
    with _lock:
        handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(data, None)
        request = Vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        request.setUsesLanguageCorrection_(True)
        try:
            request.setRecognitionLanguages_(list(languages))
        except Exception:
            pass                    # an older macOS without Chinese: its default (English)
        if hasattr(request, "setAutomaticallyDetectsLanguage_"):
            request.setAutomaticallyDetectsLanguage_(False)
        ok, error = handler.performRequests_error_([request], None)
        if not ok:
            raise MacError(f"Vision text recognition failed: {error}")
        results = list(request.results() or [])
    lines = []
    for observation in results:
        candidates = observation.topCandidates_(1)
        if not candidates:
            continue
        candidate = candidates[0]
        text = str(candidate.string())
        if not text.strip():
            continue
        score = float(candidate.confidence())
        line_box = _box(_rect(observation), width, height)
        lines.append((text, score, _words(candidate, text, line_box, width, height, score, Foundation)))
    lines.sort(key=lambda item: (round(item[2][0][1][1] / 8), item[2][0][1][0]))   # top to bottom, left to right
    return lines
