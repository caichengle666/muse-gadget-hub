"""Move a Muse account between devices: export and import its pairing.json
and SDK token. The Android app (droidapp) and the Windows control center
(``python -m musegadget.transfer``) share these rules.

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


def import_text(directory: Path, text: str, force: bool = False) -> dict:
    """Take one file copied from another device: an SDK token or a pairing.json.
    A pairing of the owner already here whose saved tokens are older than the ones
    here (they rotate) is refused unless ``force``: it would bring back revoked tokens."""
    from token_wizard import save_token as save, valid_token
    text = (text or "").lstrip("\ufeff").strip()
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
                return {"error": "already paired"}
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


def names(root: Path | None = None) -> dict:
    """Every paired account as screens show it (id, shown name, Muse name, note)."""
    root = root or config.state_dir()
    return {"accounts": config.account_view([n for n, _ in config.accounts(root)], root)}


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
    args = ap.parse_args(argv)
    try:
        directory = config.account_dir(args.account)
    except ValueError as exc:
        result: dict = {"error": str(exc)}
    else:
        if args.cmd == "delete":
            result = delete(args.account)
        elif args.cmd == "note":
            result = note(args.account, args.text)
        elif args.cmd == "names":
            result = names()
            if args.plain:
                for a in result["accounts"]:
                    print(f"{a['name']}\t{a['label']}\t{a['note']}")
                return 0
        elif args.cmd == "import":
            results = []
            for name in args.files:
                try:
                    text = Path(name).read_text(encoding="utf-8-sig")
                except (OSError, UnicodeDecodeError) as exc:
                    results.append({"file": name, "error": f"cannot read: {exc}"})
                    continue
                results.append({"file": name, **import_text(directory, text, args.force)})
            result = {"results": results}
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
