"""Move a Muse account between devices: export and import its pairing.json
and SDK token. The Android app (droidapp) and the Windows control center
(``python -m musegadget.transfer``) share these rules.

Every screen (Windows control center, Linux menu, Mac dashboard, iPhone and
Android apps) follows one model:

- importing is how an account comes onto this device, so it happens only when
  adding an account (``add``): pasted text, a picked file, or Bluetooth pairing
  with a token. It never lands on an account that is already here;
- an account already here is maintained, not imported into: its SDK token is
  changed (``import --expect token``), and its pairing is replaced only after
  the owner confirms (``import --expect pairing --replace``).

A pairing moves with its owner: once imported elsewhere, the copy here must
stop (forget) or the two devices fight over one Muse device record.
identity.json is not part of it: its MAC only matters while pairing (the
advertised name and the new node id); a paired device runs on the node id
stored in pairing.json.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from musegadget import config


def kind_of(text: str) -> str:
    """What a pasted text or a file holds: "token", "pairing" or "" (neither)."""
    from token_wizard import valid_token
    text = (text or "").lstrip("\ufeff").strip()
    if valid_token(text):
        return "token"
    try:
        record = json.loads(text)
    except ValueError:
        return ""
    return "pairing" if config.pairing_problem(record) is None else ""


def import_text(directory: Path, text: str, force: bool = False, expect: str = "",
                replace: bool = False) -> dict:
    """Take one file copied from another device: an SDK token or a pairing.json.
    A pairing of the owner already here whose saved tokens are older than the ones
    here (they rotate) is refused unless ``force``: it would bring back revoked tokens.
    ``expect`` ("token" or "pairing") refuses the other kind, so a button that says
    what it changes never does something else. A pairing of another Muse device record
    is refused unless ``replace`` (the owner confirmed replacing it)."""
    from token_wizard import save_token as save, valid_token
    text = (text or "").lstrip("\ufeff").strip()
    found = kind_of(text)
    if expect and found and found != expect:
        return {"error": f"this is {'a pairing file' if found == 'pairing' else 'an SDK token'}, not "
                         f"{'a pairing file' if expect == 'pairing' else 'an SDK token'}"}
    try:
        if valid_token(text):
            save(directory, text)
            return {"imported": "token"}
        try:
            record = json.loads(text)
        except ValueError:
            record = None
        if config.pairing_problem(record) is not None:
            return {"error": "not a pairing.json or SDK token file"}
        with config.owner_lock(directory):
            saved = config.load_json(config.PAIRING_FILE, directory)
            if (config.pairing_problem(saved) is None
                    and config.pairing_owner(saved) != config.pairing_owner(record)):
                if not replace:
                    return {"error": "already paired"}
                # The owner confirmed: the old pairing goes, as "forget" would remove it.
                for name in (config.PAIRING_SIDECAR, config.IDENTITY_FILE, config.MUSE_FILE):
                    (Path(directory) / name).unlink(missing_ok=True)
                force = True
            current = config.load_pairing(directory) if saved is not None else None
            if (not force and config.pairing_problem(current) is None
                    and config.pairing_owner(current) == config.pairing_owner(record)
                    and current.get("access_token_saved_at", 0) > record.get("access_token_saved_at", 0)):
                return {"error": "this device already has newer tokens for this pairing"}
            config.save_json(config.PAIRING_FILE, record, directory)
            (Path(directory) / config.PAIRING_SIDECAR).unlink(missing_ok=True)
            if config.pairing_owner(saved) != config.pairing_owner(record):
                # Another pairing (maybe another Muse): its old inbox chat id is stray.
                (Path(directory) / config.INBOX_FILE).unlink(missing_ok=True)
    except (OSError, ValueError) as exc:
        return {"error": str(exc)}
    return {"imported": "pairing", "node_id": record["node_id"]}


def account_exists(name: str, root: Path | None = None) -> bool:
    """An account is here once it has a pairing or a saved SDK token."""
    root = root or config.state_dir()
    directory = config.account_dir(name, root)
    return (directory / config.PAIRING_FILE).is_file() or (directory / config.SDK_TOKEN_FILE).is_file()


# One rule on every platform (Windows, Linux, macOS, Android, iPhone): an account's state is
# decided by its pairing.json alone; sdk_token and identity.json do not count.
#   paired     - pairing.json is there
#   unfinished - the folder holds other files (a token saved for a pairing that never
#                completed): 添加账号 may take the name again and finish it
#   none       - nothing there
PAIRED, UNFINISHED, NONE = "paired", "unfinished", "none"


def account_state(name: str, root: Path | None = None) -> str:
    root = root or config.state_dir()
    try:
        directory = config.account_dir(name, root)
    except ValueError:
        return NONE
    if (directory / config.PAIRING_FILE).is_file():
        return PAIRED
    if (directory / config.SDK_TOKEN_FILE).is_file():
        return UNFINISHED
    return NONE


def unfinished(name: str, root: Path | None = None) -> bool:
    return account_state(name, root) == UNFINISHED


def discard_unfinished_dir(directory: Path) -> bool:
    """Remove an account folder that a failed or cancelled pairing made: only a folder
    under accounts/ (never main's state dir) with no pairing.json. True when removed."""
    import shutil
    directory = Path(directory)
    if directory.parent.name != config.ACCOUNTS_DIR or not directory.is_dir():
        return False
    if (directory / config.PAIRING_FILE).exists():
        return False
    shutil.rmtree(directory, ignore_errors=True)
    return not directory.exists()


def discard_unfinished(name: str, root: Path | None = None) -> bool:
    root = root or config.state_dir()
    if name == config.MAIN_ACCOUNT:
        return False
    try:
        return discard_unfinished_dir(config.account_dir(name, root))
    except ValueError:
        return False


def existing_names(root: Path | None = None) -> list:
    """Every account here by the account_exists test (a pairing or a saved SDK token):
    main first, then the others by name. What screens that pick an existing account list,
    so an account added with only a token can be managed, re-paired or deleted."""
    root = root or config.state_dir()
    found = [config.MAIN_ACCOUNT] if account_exists(config.MAIN_ACCOUNT, root) else []
    folder = root / config.ACCOUNTS_DIR
    if folder.is_dir():
        for d in sorted(folder.iterdir()):
            if d.is_dir() and d.name != config.MAIN_ACCOUNT:
                try:
                    if account_exists(d.name, root):
                        found.append(d.name)
                except ValueError:          # not an account name
                    pass
    return found


def suggest_name(root: Path | None = None, stem: str = "dev") -> str:
    """The first free account name dev1, dev2, … (what "add account" offers)."""
    root = root or config.state_dir()
    n = 1
    while account_exists(f"{stem}{n}", root) or (root / config.ACCOUNTS_DIR / f"{stem}{n}").exists():
        n += 1
    return f"{stem}{n}"


def add(name: str, text: str, root: Path | None = None, force: bool = False) -> dict:
    """Add account ``name`` to this device from a pasted text or a file's contents (a
    pairing.json or an SDK token). Refused when a paired account by that name is here:
    adding never overwrites a pairing (替换配对 does). An unfinished one (a token, no
    pairing.json) takes the file. A folder made for a failed import is removed again."""
    import shutil
    root = root or config.state_dir()
    try:
        directory = config.account_dir(name, root)
    except ValueError as exc:
        return {"error": str(exc)}
    if account_state(name, root) == PAIRED:
        return {"error": f"account {name} already exists"}
    if not kind_of(text):
        return {"error": "not a pairing.json or SDK token file"}
    made = not directory.exists()
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {"error": str(exc)}
    result = import_text(directory, text, force=force)
    if "error" in result:
        if made and name != config.MAIN_ACCOUNT:
            shutil.rmtree(directory, ignore_errors=True)
        return result
    order = [n for n, _ in config.accounts(root)]
    if result["imported"] == "pairing" and not config.primary_account(root) and order == [name]:
        try:
            (root / config.PRIMARY_FILE).write_text(name + "\n", encoding="utf-8")
        except OSError:
            pass
    return {"account": name, **result}


def add_many(name: str, texts: list, root: Path | None = None, force: bool = False) -> list:
    """Add account ``name`` from several files picked together (pairing.json and sdk_token):
    the first usable one adds the account (a pairing first), the rest go into that new
    account. One result per text, in the order given."""
    root = root or config.state_dir()
    order = sorted(range(len(texts)), key=lambda i: kind_of(texts[i] or "") != "pairing")
    results: list = [None] * len(texts)
    added = False
    for i in order:
        text = texts[i]
        if text is None:
            results[i] = {"error": "cannot read"}
        elif not added:
            results[i] = add(name, text, root, force)
            added = "error" not in results[i]
            if not added and "already exists" in results[i]["error"]:
                for j in order:
                    results[j] = results[j] or dict(results[i])
                return results
        else:
            results[i] = import_text(config.account_dir(name, root), text, force=force)
    return results


def same_credential_text(a: str, b: str) -> bool:
    """Whether two texts hold the same credential: whitespace and line endings (a paste
    typed line by line, CRLF from Windows) and a BOM do not count."""
    def norm(t: str) -> str:
        return "".join((t or "").replace("\ufeff", "").split())
    return bool(norm(a)) and norm(a) == norm(b)


def clear_clipboard_if(text: str) -> bool:
    """After a pasted credential was taken: empty the clipboard when it still holds it
    (it would stay there, and sync to the owner's other devices)."""
    try:
        from musegadget.clipboard import clipboard_get, clipboard_set
        held = clipboard_get({}).get("text", "")
        if held and same_credential_text(held, text):
            return "error" not in clipboard_set({"text": ""})
    except Exception:
        pass
    return False


def export_text(directory: Path, kind: str) -> dict:
    """One credential file of an account; its contents are never logged."""
    if kind == "pairing":
        record = config.load_pairing(directory)      # newest tokens, sidecar included
        if config.pairing_problem(record) is not None:
            return {"error": "this account has no valid pairing"}
        return {"filename": "pairing.json", "mime": "application/json",
                "text": json.dumps(record, ensure_ascii=False, indent=2) + "\n"}
    if kind == "token":
        try:
            token = config.sdk_token(directory, use_env=False)
        except ValueError as exc:
            return {"error": str(exc)}
        if not token:
            return {"error": "this account has no saved SDK token"}
        return {"filename": "sdk_token", "mime": "text/plain", "text": token + "\n"}
    return {"error": "kind must be pairing or token"}


def forget(directory: Path) -> dict:
    """Remove an account's pairing (it pairs again as a new device), under the
    owner lock: a daemon saving rotated tokens meanwhile cannot bring it back."""
    if not Path(directory).is_dir():
        return {"forgotten": True}
    try:
        with config.owner_lock(directory):
            for name in (config.PAIRING_FILE, config.PAIRING_SIDECAR, config.IDENTITY_FILE,
                         config.MUSE_FILE, config.INBOX_FILE):
                try:
                    (directory / name).unlink()
                except FileNotFoundError:
                    pass
    except OSError as exc:
        return {"error": str(exc)}
    return {"forgotten": True}


def delete(name: str, root: Path | None = None) -> dict:
    """Remove an account from this device. The main account keeps its folder
    (it is the state dir: device names, logs, other accounts) and loses its
    pairing, identity and SDK token; any other account's folder goes entirely.
    primary.txt naming it is cleared. The Muse cloud still lists the device
    until it is removed in the Muse app."""
    import shutil
    root = root or config.state_dir()
    try:
        directory = config.account_dir(name, root)
    except ValueError as exc:
        return {"error": str(exc)}
    order = [n for n, _ in config.accounts(root)]
    was_primary = config.effective_primary(order, root) == name
    if name == config.MAIN_ACCOUNT:
        result = forget(directory)
        if "error" in result:
            return result
        try:
            (directory / config.SDK_TOKEN_FILE).unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            return {"error": str(exc)}
    else:
        accounts_root = (root / config.ACCOUNTS_DIR).resolve()
        target = directory.resolve()
        if target.parent != accounts_root:
            return {"error": "refusing to delete outside the accounts folder"}
        if not target.is_dir():
            return {"error": "no such account"}
        try:
            shutil.rmtree(target)
        except OSError as exc:
            return {"error": str(exc)}
    result = {"deleted": name}
    heir = hand_over_primary(name, order, was_primary, root)
    if heir:
        result["primary"] = heir
    if name in config.account_notes(root):     # a new account by this name starts without one
        try:
            config.set_account_note(name, "", root)
        except (OSError, ValueError):
            pass
    return result


def hand_over_primary(name: str, order: list, was_primary: bool, root: Path) -> str:
    """After ``name`` lost its pairing: when it was the primary, the next account
    in ``order`` becomes primary (primary.txt), so nothing has to be chosen again;
    a running daemon follows within seconds. The new primary, or empty."""
    try:
        heir = config.next_account(order, name, [n for n, _ in config.accounts(root)]) if was_primary else ""
        if heir:
            (root / config.PRIMARY_FILE).write_text(heir + "\n", encoding="utf-8")
        elif config.primary_account(root) == name:
            (root / config.PRIMARY_FILE).unlink()
        return heir
    except OSError:
        return ""


def note(name: str, text: str, root: Path | None = None) -> dict:
    """Set the owner's note on an account (empty removes it)."""
    root = root or config.state_dir()
    try:
        notes = config.set_account_note(name, text, root)
    except (OSError, ValueError) as exc:
        return {"error": str(exc)}
    return {"account": name, "note": notes.get(name, "")}


def names(root: Path | None = None, everyone: bool = False) -> dict:
    """Every paired account as screens show it (id, shown name, Muse name, note);
    ``everyone``: every account here (account_exists), token-only ones included."""
    root = root or config.state_dir()
    ids = existing_names(root) if everyone else [n for n, _ in config.accounts(root)]
    return {"accounts": config.account_view(ids, root)}


def _write(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(path)


def main(argv: list[str] | None = None) -> int:
    """CLI for the Windows control center. Prints one JSON object; exit 1 on error."""
    ap = argparse.ArgumentParser(prog="python -m musegadget.transfer")
    ap.add_argument("--account", default=config.MAIN_ACCOUNT)
    sub = ap.add_subparsers(dest="cmd", required=True)
    imp = sub.add_parser("import", help="import pairing.json / sdk_token files")
    imp.add_argument("files", nargs="+")
    imp.add_argument("--force", action="store_true",
                     help="replace this account's pairing even with older tokens")
    imp.add_argument("--expect", choices=("pairing", "token"), default="",
                     help="refuse a file of the other kind")
    imp.add_argument("--replace", action="store_true",
                     help="replace a pairing of another Muse device record (the owner confirmed)")
    imp.add_argument("--clear-clipboard", action="store_true",
                     help="empty the clipboard afterwards when it still holds the imported text")
    ad = sub.add_parser("add", help="add a new account (--account) from a file, stdin or the clipboard")
    src = ad.add_mutually_exclusive_group(required=True)
    src.add_argument("--file", action="append",
                     help="a pairing.json or sdk_token; repeat it for both (picked together)")
    src.add_argument("--stdin", action="store_true")
    src.add_argument("--clipboard", action="store_true")
    ad.add_argument("--force", action="store_true")
    ad.add_argument("--clear-clipboard", action="store_true",
                    help="the text was pasted: empty the clipboard afterwards when it still holds it")
    sub.add_parser("suggest-name", help="the first free account name (dev1, dev2, …)")
    sub.add_parser("exists", help="whether --account is already on this device, and its state "
                                  "(paired / unfinished / none)")
    exp = sub.add_parser("export", help="write one credential file")
    exp.add_argument("--kind", choices=("pairing", "token"), required=True)
    exp.add_argument("--out", required=True)
    sub.add_parser("forget", help="remove this account's pairing")
    sub.add_parser("delete", help="remove this account from this device")
    nt = sub.add_parser("note", help="set the owner's note on this account (empty removes it)")
    nt.add_argument("--text", default="")
    ls = sub.add_parser("names", help="every paired account as screens show it")
    ls.add_argument("--plain", action="store_true",
                    help="one line per account: id, shown name, note (tab separated)")
    ls.add_argument("--all", action="store_true",
                    help="every account here (a pairing or a saved SDK token), not only paired ones")
    args = ap.parse_args(argv)
    try:
        directory = config.account_dir(args.account)
    except ValueError as exc:
        result: dict = {"error": str(exc)}
    else:
        if args.cmd == "suggest-name":
            result = {"name": suggest_name()}
        elif args.cmd == "exists":
            result = {"account": args.account, "exists": account_exists(args.account),
                      "state": account_state(args.account)}
        elif args.cmd == "add" and args.file and len(args.file) > 1:
            texts = []
            for name in args.file:
                try:
                    texts.append(Path(name).read_text(encoding="utf-8-sig"))
                except (OSError, UnicodeDecodeError):
                    texts.append(None)
            results = [{"file": f, **r} for f, r in zip(args.file, add_many(args.account, texts))]
            texts = []
            result = {"account": args.account, "results": results}
            if all("error" in r for r in results):
                result["error"] = "; ".join(f"{Path(r['file']).name}: {r['error']}" for r in results)
        elif args.cmd == "add":
            text = ""
            try:
                if args.file:
                    text = Path(args.file[0]).read_text(encoding="utf-8-sig")
                elif args.stdin:
                    text = sys.stdin.read()
                else:
                    from musegadget.clipboard import clipboard_get
                    got = clipboard_get({})
                    text = got.get("text", "") if "error" not in got else ""
                    if not text:
                        raise OSError(got.get("error") or "the clipboard is empty")
            except (OSError, UnicodeDecodeError) as exc:
                result = {"error": f"cannot read: {exc}"}
            else:
                result = add(args.account, text, force=args.force)
                if "error" not in result and (args.clipboard or args.clear_clipboard):
                    result["clipboard_cleared"] = clear_clipboard_if(text)
        elif args.cmd == "delete":
            result = delete(args.account)
        elif args.cmd == "note":
            result = note(args.account, args.text)
        elif args.cmd == "names":
            result = names(everyone=args.all)
            if args.plain:
                for a in result["accounts"]:
                    print(f"{a['name']}\t{a['label']}\t{a['note']}")
                return 0
        elif args.cmd == "import":
            results = []
            result_cleared = False
            for name in args.files:
                try:
                    text = Path(name).read_text(encoding="utf-8-sig")
                except (OSError, UnicodeDecodeError) as exc:
                    results.append({"file": name, "error": f"cannot read: {exc}"})
                    continue
                results.append({"file": name, **import_text(directory, text, args.force, args.expect,
                                                            args.replace)})
                if args.clear_clipboard and "error" not in results[-1]:
                    results[-1]["clipboard_cleared"] = clear_clipboard_if(text)
                    if results[-1]["clipboard_cleared"]:
                        result_cleared = True
            result = {"results": results}
            if args.clear_clipboard:
                result["clipboard_cleared"] = result_cleared
            if any("error" in r for r in results):
                result["error"] = "; ".join(f"{Path(r['file']).name}: {r['error']}"
                                            for r in results if "error" in r)
        elif args.cmd == "export":
            result = export_text(directory, args.kind)
            if "error" not in result:
                try:
                    _write(Path(args.out), result.pop("text"))
                    result["written"] = args.out
                except OSError as exc:
                    result = {"error": str(exc)}
        else:
            result = forget(directory)
    print(json.dumps(result, ensure_ascii=True))     # any console code page (cp936) prints it
    return 1 if "error" in result else 0


if __name__ == "__main__":
    sys.exit(main())
