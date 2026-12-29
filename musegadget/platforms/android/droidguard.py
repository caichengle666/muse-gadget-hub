"""拦截规则 on an Android phone: the owner's rules, checked in the daemon.

A PC's guard is a program the daemon runs (``guard.json``, ``guard.py``);
a phone has no handy interpreter for that, so its owner writes rules
instead, in the app (a list of blocked apps, and JSON for the rest). They
live in ``guard-rules.json`` in the state folder and are read again when
the file changes, so an edit in the app holds from the next command::

    {
      "blocked_apps": ["com.tencent.mm", "com.eg.android.AlipayGphone"],
      "paused": false,
      "payment_apps": ["com.eg.android.AlipayGphone", "com.unionpay"],
      "rules": [
        {"commands": ["system.run", "code.run"], "contains": ["reboot"], "reason": "no reboots"},
        {"deletes_in": ["/sdcard/DCIM"], "reason": "photos stay"},
        {"commands": ["screen.*"], "when_app": ["com.android.settings"]},
        {"commands": ["file.write"], "path": ["/sdcard/Documents/private"]}
      ]
    }

- ``blocked_apps``: app.start of one of them is refused, and so is any touch,
  typing or ui.act while one of them is in front (or under the touched
  point); back, home, recents and media keys still work, so Muse can leave.
  The screen is never read (screen.capture, OCR, find_image, pixel reads,
  ui.tree, ui.find) while any visible window belongs to one of them, not
  only the app in front. These refusals say ``policy``: the owner's choice,
  Muse should not retry.
- ``paused``: true holds Muse off the phone: every command but
  device.health / device.guide / device.diagnose is refused (``policy``),
  checked before every step of a sequence, a routine or a trigger too.
- ``payment_apps``: packages that, seen on screen while Muse works, make the
  phone remind its owner with a notification (nothing is refused). Absent:
  ``DEFAULT_PAYMENT_APPS``; ``[]`` turns the reminder off. WeChat Pay has no
  package of its own, so WeChat is not in the default list (add
  ``com.tencent.mm`` to be reminded whenever WeChat is on screen).
- ``rules``: each refuses what matches all of its parts: ``commands`` (names,
  ``*`` wildcards; default every command), ``when_app`` (an app in front),
  ``package`` (app.start of it), ``path`` (file.* under it, file.download's
  dest included, or system.run / code.run mentioning it), ``deletes_in``
  (system.run / code.run deleting there, file.write / file.download replacing
  a file there), ``contains`` / ``regex`` (text in
  any parameter). ``reason`` is what Muse is told.

Checked where the input is sent (touch, keys, ui.act, app.start), so trigger
steps, input.sequence, routines and custom commands are held to the same
rules as single commands. A file that cannot be read refuses every command
but device.health / device.guide / device.diagnose until it is fixed.
"""

from __future__ import annotations

import fnmatch
import json
import logging
import os
import posixpath
import re
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from musegadget import config, focusguard
from musegadget.platforms.android import droid
from musegadget.platforms.android.droid import DroidError

log = logging.getLogger(__name__)

FILE_NAME = "guard-rules.json"
MAX_FILE_BYTES = 64 * 1024
MAX_RULES = 200
MAX_ITEMS = 100
ALWAYS_ALLOWED = ("device.health", "device.guide", "device.diagnose")
INPUT_COMMANDS = ("input.touch", "input.keyboard", "ui.act")
FREE_KEYS = {"back", "home", "recents"} | set(focusguard.MEDIA_KEYS)
_KEYS = {"blocked_apps", "rules", "paused", "payment_apps"}
# Read-screen bridge operations: each is checked first (no read while a blocked app shows).
READ_OPS = frozenset({"screenshot", "pixels", "ocr", "find_image", "tree", "find"})
DEFAULT_PAYMENT_APPS = (
    "com.eg.android.AlipayGphone",          # 支付宝
    "com.unionpay",                         # 云闪付
    "com.jd.jrapp",                         # 京东金融
    "com.paypal.android.p2pmobile",         # PayPal
    "jp.ne.paypay.android.app",             # PayPay
    "com.google.android.apps.walletnfcrel", # Google Wallet
    "com.samsung.android.spay",             # Samsung Wallet
    "com.huawei.wallet",                    # 华为钱包
)
PAYMENT_REMIND_S = 600          # the same app again after this long
POLICY = "policy"
_POLICY_NOTE = " [policy: the owner's choice on this phone; do not retry]"
_RULE_KEYS = {"commands", "when_app", "package", "path", "deletes_in", "contains", "regex", "reason"}
_PACKAGE = re.compile(r"^[A-Za-z0-9_.*?\-]{1,200}$")
_COMMAND = re.compile(r"^[a-z0-9_.*?\-]{1,80}$")
# Shared storage under its other names: /sdcard/DCIM and /storage/emulated/0/DCIM are one folder.
STORAGE_ALIASES = ("/storage/emulated/0", "/sdcard", "/storage/self/primary", "/mnt/sdcard")
_DELETE = re.compile(r"(?i)(\brm\b|\brmdir\b|\bunlink\b|\bshred\b|\bdelete\b|-delete\b|os\.remove|"
                     r"os\.unlink|os\.rmdir|shutil\.rmtree|\.unlink\(|\.rmdir\(|\bmv\b|os\.rename|"
                     r"os\.replace|\btruncate\b)")
EXAMPLE = {
    "blocked_apps": ["com.eg.android.AlipayGphone"],
    "rules": [
        {"commands": ["system.run", "code.run"], "contains": ["reboot", "pm uninstall"],
         "reason": "不允许重启和卸载 App"},
        {"deletes_in": ["/sdcard/DCIM", "/sdcard/Pictures"], "reason": "不允许删除照片"},
        {"commands": ["screen.*"], "when_app": ["com.android.settings"], "reason": "不截设置页"},
    ],
}


class RulesError(ValueError):
    """guard-rules.json is not valid."""


@dataclass(frozen=True)
class Rule:
    commands: tuple = ()
    when_app: tuple = ()
    package: tuple = ()
    path: tuple = ()
    deletes_in: tuple = ()
    contains: tuple = ()
    regex: object = None
    reason: str = ""


@dataclass(frozen=True)
class Rules:
    blocked_apps: tuple = ()
    rules: tuple = ()
    problem: str = ""
    raw: dict = field(default_factory=dict, compare=False)
    paused: bool = False
    payment_apps: tuple = DEFAULT_PAYMENT_APPS

    @property
    def empty(self) -> bool:
        """Nothing to refuse (the payment reminder refuses nothing)."""
        return not (self.blocked_apps or self.rules or self.problem or self.paused)


class Refusal(str):
    """A refusal's text that knows its outcome reason (``policy`` for a blocked app or a pause)."""

    def __new__(cls, text: str, reason: str = POLICY):
        out = super().__new__(cls, text)
        out.outcome_reason = reason
        return out


class PolicyError(DroidError):
    """Refused by the owner's choice (a blocked app on screen, Muse paused): never sent; don't retry."""

    outcome_reason = POLICY
    outcome_state = "not_sent"


def _policy(text: str) -> Refusal:
    return Refusal(text + _POLICY_NOTE)


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def _strings(value, where: str, pattern=None) -> tuple:
    if value is None:
        return ()
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise RulesError(f"{where} must be a list of texts")
    if len(value) > MAX_ITEMS:
        raise RulesError(f"{where}: at most {MAX_ITEMS} items")
    out = tuple(v.strip() for v in value)
    if pattern is not None:
        bad = [v for v in out if not pattern.match(v)]
        if bad:
            raise RulesError(f"{where}: {bad[0]!r} is not valid")
    return out


def normalize_path(path: str) -> str:
    """An absolute phone path, shared storage under one name (/storage/emulated/0)."""
    path = posixpath.normpath(str(path).strip())
    for alias in STORAGE_ALIASES[1:]:
        if path == alias or path.startswith(alias + "/"):
            path = STORAGE_ALIASES[0] + path[len(alias):]
            break
    return path


def _paths(value, where: str) -> tuple:
    out = _strings(value, where)
    for p in out:
        if not p.startswith("/"):
            raise RulesError(f"{where}: {p!r} must be an absolute path (/sdcard/...)")
    return tuple(normalize_path(p) for p in out)


def parse(data) -> Rules:
    """Validate guard-rules.json's contents. Raises RulesError with what is wrong."""
    if not isinstance(data, dict):
        raise RulesError("the file must hold a JSON object")
    unknown = set(data) - _KEYS
    if unknown:
        raise RulesError(f"unknown keys: {', '.join(sorted(unknown))} "
                         "(use blocked_apps, rules, paused, payment_apps)")
    blocked = _strings(data.get("blocked_apps"), "blocked_apps", _PACKAGE)
    paused = data.get("paused", False)
    if not isinstance(paused, bool):
        raise RulesError("paused must be true or false")
    payment = DEFAULT_PAYMENT_APPS if data.get("payment_apps") is None else \
        _strings(data.get("payment_apps"), "payment_apps", _PACKAGE)
    raw_rules = data.get("rules") or []
    if not isinstance(raw_rules, list):
        raise RulesError("rules must be a list of rule objects")
    if len(raw_rules) > MAX_RULES:
        raise RulesError(f"at most {MAX_RULES} rules")
    rules = []
    for index, raw in enumerate(raw_rules):
        where = f"rules[{index}]"
        if not isinstance(raw, dict):
            raise RulesError(f"{where} must be an object")
        unknown = set(raw) - _RULE_KEYS
        if unknown:
            raise RulesError(f"{where}: unknown keys {', '.join(sorted(unknown))} "
                             f"(use {', '.join(sorted(_RULE_KEYS))})")
        regex = None
        if raw.get("regex") not in (None, ""):
            if not isinstance(raw["regex"], str) or len(raw["regex"]) > 500:
                raise RulesError(f"{where}.regex must be a pattern up to 500 characters")
            try:
                regex = re.compile(raw["regex"], re.IGNORECASE)
            except re.error as exc:
                raise RulesError(f"{where}.regex: {exc}") from None
        reason = raw.get("reason", "")
        if not isinstance(reason, str) or len(reason) > 300:
            raise RulesError(f"{where}.reason must be text up to 300 characters")
        rule = Rule(commands=_strings(raw.get("commands"), f"{where}.commands", _COMMAND),
                    when_app=_strings(raw.get("when_app"), f"{where}.when_app", _PACKAGE),
                    package=_strings(raw.get("package"), f"{where}.package", _PACKAGE),
                    path=_paths(raw.get("path"), f"{where}.path"),
                    deletes_in=_paths(raw.get("deletes_in"), f"{where}.deletes_in"),
                    contains=tuple(c.casefold() for c in _strings(raw.get("contains"), f"{where}.contains")),
                    regex=regex, reason=reason.strip())
        if not (rule.commands or rule.when_app or rule.package or rule.path or rule.deletes_in
                or rule.contains or rule.regex):
            raise RulesError(f"{where} matches nothing: give commands and/or a condition")
        rules.append(rule)
    return Rules(blocked, tuple(rules), raw=data, paused=paused, payment_apps=payment)


def path(state: Path | None = None) -> Path:
    return Path(state or config.state_dir()) / FILE_NAME


def load(state: Path | None = None) -> Rules:
    """The rules in the state folder; empty without the file; refusing when it is broken."""
    file = path(state)
    try:
        raw = file.read_bytes()
    except FileNotFoundError:
        return Rules()
    except OSError as exc:
        return _broken(f"can't read it: {type(exc).__name__}")
    if len(raw) > MAX_FILE_BYTES:
        return _broken(f"larger than {MAX_FILE_BYTES} bytes")
    try:
        text = raw.decode("utf-8-sig")
        return parse(json.loads(text) if text.strip() else {})
    except RulesError as exc:
        return _broken(str(exc))
    except (ValueError, RecursionError) as exc:
        return _broken(f"not valid JSON: {type(exc).__name__}")


def _broken(why: str) -> Rules:
    log.error("%s is broken (%s): refusing commands until it is fixed", FILE_NAME, why)
    return Rules(problem=f"{FILE_NAME} is broken: {why}")


# The rules now: read again when the file changes (the app saves it while the daemon runs).
_cache_lock = threading.Lock()
_cache: dict = {}


def current(state: Path | None = None) -> Rules:
    file = path(state)
    try:
        st = file.stat()
        key = (str(file), st.st_mtime_ns, st.st_size)
    except FileNotFoundError:
        key = (str(file), None, None)
    except OSError:
        key = (str(file), "error", None)
    with _cache_lock:
        if _cache.get("key") == key:
            return _cache["rules"]
    rules = load(state)
    with _cache_lock:
        _cache.update(key=key, rules=rules)
    return rules


def forget_cache() -> None:
    with _cache_lock:
        _cache.clear()


# ---------------------------------------------------------------------------
# Checking
# ---------------------------------------------------------------------------

def _app_matches(package: str, patterns) -> bool:
    package = str(package or "")
    return bool(package) and any(fnmatch.fnmatchcase(package, p) for p in patterns)


def _front_package(windows=None) -> str:
    from musegadget.platforms.android import droidcmds
    try:
        front = droidcmds._front(windows if windows is not None else droidcmds.guard_windows())
    except DroidError:
        return ""
    return str((front or {}).get("exe") or "")


def _texts(value, out: list, depth: int = 0) -> list:
    if depth > 6 or len(out) > 500:
        return out
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, dict):
        for v in value.values():
            _texts(v, out, depth + 1)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _texts(v, out, depth + 1)
    return out


def _mentions(text: str, folder: str) -> bool:
    """``text`` names ``folder`` (any alias of shared storage) or something inside it."""
    names = [folder]
    if folder == STORAGE_ALIASES[0] or folder.startswith(STORAGE_ALIASES[0] + "/"):
        rest = folder[len(STORAGE_ALIASES[0]):]
        names = [alias + rest for alias in STORAGE_ALIASES]
    for name in names:
        for m in re.finditer(re.escape(name), text):
            after = text[m.end():m.end() + 1]
            if after in ("", "/", " ", "'", '"', "\n", ";", ")", "*", "&", "|", "\t"):
                return True
    return False


def _under(target: str, folder: str) -> bool:
    target = normalize_path(target)
    return target == folder or target.startswith(folder.rstrip("/") + "/")


def _app_start_package(params: dict) -> str:
    """The app app.start would open (package, the app named, or a uri's package)."""
    if params.get("package"):
        return str(params["package"])
    if params.get("name"):
        try:
            apps = droid.call("apps", query=str(params["name"])).get("apps") or []
        except DroidError:
            return ""
        exact = next((a for a in apps if str(a.get("label", "")).casefold() == str(params["name"]).casefold()), None)
        return str((exact or (apps[0] if apps else {})).get("package") or "")
    uri = str(params.get("uri") or "")
    m = re.search(r"(?:;package=|;component=)([A-Za-z0-9_.]+)", uri)
    return m.group(1) if m else ""


class Check:
    """One command's facts, read once and only when a rule asks for them."""

    def __init__(self, command: str, params: dict, windows=None) -> None:
        self.command, self.params = command, params if isinstance(params, dict) else {}
        self._windows = windows
        self._front = None
        self._start = None
        self._text = None

    @property
    def windows(self) -> list:
        if self._windows is None:
            from musegadget.platforms.android import droidcmds
            try:
                self._windows = droidcmds.guard_windows()
            except DroidError:
                self._windows = []
        return self._windows

    @property
    def front(self) -> str:
        if self._front is None:
            self._front = _front_package(self.windows)
        return self._front

    @property
    def start_package(self) -> str:
        if self._start is None:
            self._start = _app_start_package(self.params) if self.command == "app.start" else ""
        return self._start

    @property
    def text(self) -> str:
        if self._text is None:
            self._text = "\n".join(_texts(self.params, []))
        return self._text

    def code(self) -> str:
        if self.command == "system.run":
            return str(self.params.get("command") or "")
        if self.command == "code.run":
            return str(self.params.get("code") or "")
        return ""


def _file_target(c: Check):
    """The path a file.* command works on: path, or file.download's dest."""
    if not c.command.startswith("file."):
        return None
    if c.command == "file.download":
        return c.params.get("dest")
    return c.params.get("path")


def _rule_hits(rule: Rule, c: Check) -> bool:
    if rule.commands and not any(fnmatch.fnmatchcase(c.command, p) for p in rule.commands):
        return False
    if rule.package and not (c.command == "app.start" and _app_matches(c.start_package, rule.package)):
        return False
    if rule.path:
        target = _file_target(c)
        if isinstance(target, str) and target:
            if not any(_under(target, p) for p in rule.path):
                return False
        elif not any(_mentions(c.code(), p) for p in rule.path):
            return False
    if rule.deletes_in:
        code = c.code()
        if code:
            if not (_DELETE.search(code) and any(_mentions(code, p) for p in rule.deletes_in)):
                return False
        elif c.command in ("file.write", "file.download"):
            target = str(_file_target(c) or "")
            if not (target and any(_under(target, p) for p in rule.deletes_in) and os.path.exists(target)):
                return False
        else:
            return False
    if rule.contains and not any(word in c.text.casefold() for word in rule.contains):
        return False
    if rule.regex is not None and not rule.regex.search(c.text):
        return False
    if rule.when_app and not _app_matches(c.front, rule.when_app):
        return False
    return True


def _why(rule: Rule, c: Check) -> str:
    if rule.reason:
        return rule.reason
    parts = [f"{c.command} is not allowed"]
    if rule.when_app:
        parts.append(f"while {c.front} is in front")
    if rule.package:
        parts.append(f"for {c.start_package}")
    return " ".join(parts)


def refusal(command: str, params: dict, rules: Rules | None = None, windows=None,
            point: tuple[int, int] | None = None) -> str:
    """Why the owner's rules refuse this command; empty when it may run."""
    rules = current() if rules is None else rules
    if command in ALWAYS_ALLOWED or rules.empty:
        return ""
    if rules.problem:
        return f"refused: {rules.problem}; fix it in the Muse Gadget app (拦截规则)"
    if rules.paused:
        return _policy("refused: the owner paused Muse on this phone (拦截规则 › 暂停)")
    c = Check(command, params, windows)
    if rules.blocked_apps:
        if command == "app.start" and _app_matches(c.start_package, rules.blocked_apps):
            return _policy(f"refused by the owner's rules: {c.start_package} is a blocked app")
        if command in INPUT_COMMANDS and not _free_keys(command, c.params):
            if _app_matches(c.front, rules.blocked_apps):
                return _policy(f"refused by the owner's rules: {c.front} is in front (a blocked app)")
            under = _package_at(point, c.windows)
            if under and _app_matches(under, rules.blocked_apps):
                return _policy(f"refused by the owner's rules: the point is on {under} (a blocked app)")
    for rule in rules.rules:
        if _rule_hits(rule, c):
            return f"refused by the owner's rules: {_why(rule, c)}"
    return ""


def _free_keys(command: str, params: dict) -> bool:
    """Keys that only leave an app (back, home, recents) or act on the whole phone (media)."""
    if command != "input.keyboard" or params.get("text") is not None or params.get("keys") is None:
        return False
    try:
        keys = [focusguard.media_key(k) or k.lower() for k in focusguard.key_presses(params["keys"])]
    except Exception:
        return False
    return bool(keys) and all(k in FREE_KEYS for k in keys)


def _package_at(point, windows=None) -> str:
    if point is None:
        return ""
    from musegadget.platforms.android import droidcmds
    try:
        listed = windows if windows is not None else droidcmds.guard_windows()
    except DroidError:
        return ""
    under = focusguard.window_at(listed, int(point[0]), int(point[1]))
    return str((under or {}).get("exe") or "") if under and under.get("type") == "app" else ""


def check_input(command: str, params: dict, point=None) -> None:
    """Where input is sent (droidcmds, so every step of a sequence, routine or trigger):
    DroidError when the owner's rules refuse it (PolicyError for a blocked app or a pause)."""
    rules = current()
    windows = None
    if rules.payment_apps:
        windows = _visible_windows()
        remind_payment(rules, windows)
    if rules.empty:
        return
    why = refusal(command, params, rules, windows=windows, point=point)
    if why:
        raise PolicyError(why) if getattr(why, "outcome_reason", "") == POLICY else DroidError(why)


def _visible_windows() -> list:
    from musegadget.platforms.android import droidcmds
    try:
        return droidcmds.guard_windows()
    except DroidError:
        return []


def check_read(op: str) -> None:
    """Before every read of the screen (droid.call of a READ_OPS operation): refused while
    Muse is paused or any visible window, not only the one in front, is a blocked app's."""
    if op not in READ_OPS:
        return
    rules = current()
    if rules.empty and not rules.payment_apps:
        return
    if rules.paused:
        raise PolicyError(_policy("refused: the owner paused Muse on this phone (拦截规则 › 暂停)"))
    windows = _visible_windows() if (rules.blocked_apps or rules.payment_apps) else []
    if rules.payment_apps:
        remind_payment(rules, windows)
    for w in windows:
        if w.get("type") in ("app", "system") and _app_matches(w.get("exe"), rules.blocked_apps):
            raise PolicyError(_policy(f"refused by the owner's rules: a window of {w['exe']} (a blocked app) "
                                      "is on screen, so the screen is not read"))


_reminded: dict = {}            # payment package -> monotonic time of its last reminder
_seen_payment: set = set()      # payment packages on screen at the last check


def remind_payment(rules: Rules, windows: list, clock=None) -> list:
    """A payment app on screen while Muse works: the owner gets a notification (once when it
    appears, again after PAYMENT_REMIND_S). Never refuses anything. The packages reminded of."""
    import time
    now = (clock or time.monotonic)()
    seen = {str(w.get("exe") or "") for w in windows
            if w.get("type") == "app" and _app_matches(w.get("exe"), rules.payment_apps)}
    sent = []
    for package in sorted(seen):
        last = _reminded.get(package)
        if package in _seen_payment and last is not None and now - last < PAYMENT_REMIND_S:
            continue
        try:
            droid.call("payment_alert", package=package)
        except DroidError as exc:
            log.debug("payment reminder not shown: %s", exc)
            continue
        _reminded[package] = now
        sent.append(package)
    _seen_payment.clear()
    _seen_payment.update(seen)
    return sent


class RuleGuard:
    """The executor's guard on the phone: the owner's rules, then guard.json's program if any."""

    def __init__(self, state: Path | None = None, exec_guard=None) -> None:
        self.state = state
        self.exec_guard = exec_guard

    def check(self, command: str, params: dict) -> str:
        """Empty, or why it is refused; a Refusal (outcome_reason ``policy``) for a blocked app or a pause."""
        try:
            return refusal(command, params, current(self.state))
        except Exception as exc:        # a rule that cannot be checked refuses, never passes
            log.exception("checking the owner's rules failed")
            return f"refused: the owner's rules could not be checked ({type(exc).__name__})"


# ---------------------------------------------------------------------------
# The app's 拦截规则 screen
# ---------------------------------------------------------------------------

def read_for_app(state: Path | None = None) -> dict:
    """What the screen shows: the file's text (or an example), the blocked apps, any problem."""
    file = path(state)
    text = ""
    try:
        text = file.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        pass
    except OSError as exc:
        return {"text": "", "blocked_apps": [], "problem": f"can't read it: {type(exc).__name__}",
                "example": json.dumps(EXAMPLE, ensure_ascii=False, indent=2)}
    rules = load(state)
    return {"text": text, "exists": file.exists(), "blocked_apps": list(rules.blocked_apps),
            "rules": len(rules.rules), "problem": rules.problem, "paused": rules.paused,
            "payment_apps": list(rules.payment_apps),
            "example": json.dumps(EXAMPLE, ensure_ascii=False, indent=2), "path": str(file)}


def save_text(text: str, state: Path | None = None) -> dict:
    """Check and save the JSON the owner wrote (empty text: no rules)."""
    text = str(text or "")
    if len(text.encode("utf-8")) > MAX_FILE_BYTES:
        return {"error": f"too large (max {MAX_FILE_BYTES // 1024} KB)"}
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError as exc:
        return {"error": f"not valid JSON: {exc}"}
    try:
        rules = parse(data)
    except RulesError as exc:
        return {"error": str(exc)}
    _write(path(state), json.dumps(data, ensure_ascii=False, indent=2) + "\n" if data else "")
    return {"saved": True, "blocked_apps": list(rules.blocked_apps), "rules": len(rules.rules),
            "paused": rules.paused}


def set_blocked_apps(packages, state: Path | None = None) -> dict:
    """The picker's choice: replace blocked_apps, keep the other rules as they are."""
    if isinstance(packages, str):
        try:
            packages = json.loads(packages)
        except ValueError:
            return {"error": "not a list of packages"}
    current_rules = load(state)
    if current_rules.problem:
        return {"error": current_rules.problem + "; fix the JSON first"}
    data = dict(current_rules.raw)
    try:
        data["blocked_apps"] = list(_strings(list(packages or []), "blocked_apps", _PACKAGE))
    except RulesError as exc:
        return {"error": str(exc)}
    if not data["blocked_apps"]:
        del data["blocked_apps"]
    return save_text(json.dumps(data, ensure_ascii=False), state)


def set_paused(paused, state: Path | None = None) -> dict:
    """The 暂停 switch: hold Muse off the phone (true) or let it work again; other rules kept."""
    if isinstance(paused, str):
        paused = paused.strip().lower() in ("1", "true", "yes", "on")
    current_rules = load(state)
    if current_rules.problem:
        return {"error": current_rules.problem + "; fix the JSON first"}
    data = dict(current_rules.raw)
    if paused:
        data["paused"] = True
    else:
        data.pop("paused", None)
    out = save_text(json.dumps(data, ensure_ascii=False), state)
    if out.get("saved"):
        out["paused"] = bool(paused)
    return out


def _write(file: Path, text: str) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    if not text:
        try:
            file.unlink()
        except FileNotFoundError:
            pass
        forget_cache()
        return
    tmp = file.with_name(f".{file.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(file)
    finally:
        tmp.unlink(missing_ok=True)
    forget_cache()
