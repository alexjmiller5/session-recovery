import argparse
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import httpx

from .backup import backup, recover_state, state_lock
from .config import Config, config_path
from .credentials import enroll, receive
from .heartbeat import send_heartbeat
from .layout import plan_layout, reopen_layout
from .maintenance import check, drill, maintenance
from .registry import Registry, atomic_json
from .restic import Restic
from .restore import import_bundle, verify_snapshot
from .rex_layout import read_rex_layout, recreate_rex_session


def failure_command(config, args, exc):
    if config is None or args.repository or args.read_only:
        return []
    if args.command == "backup" and not isinstance(exc, BlockingIOError):
        return config.failure_command
    if args.command == "check" and args.scheduled:
        return config.integrity_failure_command
    if args.command == "drill" and args.scheduled:
        return config.drill_failure_command
    if args.command == "maintenance" and args.apply and config.pruning_enabled:
        return config.maintenance_failure_command
    return []


def main():
    parser = argparse.ArgumentParser(description="Encrypted offsite native agent recovery")
    parser.add_argument("--config", type=Path, default=config_path())
    parser.add_argument("--repository", help="Temporary recovery repository override")
    parser.add_argument(
        "--read-only",
        action="store_true",
        help="Use read-only recovery access without remote locks",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    conf = sub.add_parser("config")
    conf.add_argument(
        "--stdin", action="store_true", help="Validate and save JSON user configuration"
    )
    sub.add_parser("init", help="Initialize an empty encrypted repository")
    sub.add_parser("status")
    sub.add_parser("list")
    snap = sub.add_parser("backup")
    snap.add_argument("--baseline", action="store_true")
    recover = sub.add_parser("recover-state", help="Recover local protection state from offsite")
    recover.add_argument("--snapshot", default="latest")
    restore = sub.add_parser("restore", help="Restore only to a new staging directory")
    restore.add_argument("destination", type=Path)
    restore.add_argument("--snapshot", default="latest")
    imp = sub.add_parser("import", help="Explicitly import a staged native conversation")
    imp.add_argument("bundle", type=Path)
    imp.add_argument("--home", type=Path, default=Path.home())
    imp.add_argument("--map", action="append", default=[], metavar="OLD=NEW")
    imp.add_argument("--transcript-only", action="store_true")
    layout = sub.add_parser("layout", help="Preview or explicitly recreate one native Herdr tab")
    layout.add_argument("snapshot", type=Path)
    layout.add_argument("--tab", required=True)
    layout.add_argument("--space")
    layout.add_argument("--home", type=Path, default=Path.home())
    layout.add_argument("--map", action="append", default=[])
    layout.add_argument("--apply", action="store_true")
    rex = sub.add_parser("rex-layout", help="Preview or explicitly recreate a saved Rex session")
    rex.add_argument("snapshot", type=Path)
    rex.add_argument("--session", help="Exact saved session ID")
    rex.add_argument("--server", help="Explicit destination Rex server")
    rex.add_argument("--apply", action="store_true")
    for name in ["finish", "pin", "release"]:
        action = sub.add_parser(name)
        action.add_argument("key", nargs="?")
        action.add_argument("--agent", choices=["codex", "claude", "pi"])
        action.add_argument("--session")
        if name == "pin":
            action.add_argument("--off", action="store_true")
        if name == "release":
            action.add_argument("--task", required=True)
            action.add_argument(
                "--yes",
                action="store_true",
                required=True,
                help="Explicitly authorize eventual removal of this task association",
            )
    integrity_check = sub.add_parser("check")
    integrity_check.add_argument(
        "--scheduled", action="store_true", help="Send the configured scheduled integrity heartbeat"
    )
    restore_drill = sub.add_parser("drill")
    restore_drill.add_argument(
        "--scheduled", action="store_true", help="Send the configured scheduled restore heartbeat"
    )
    maint = sub.add_parser("maintenance")
    maint.add_argument("--apply", action="store_true")
    credentials = sub.add_parser(
        "credentials", help="Import JSON credentials through native secure storage"
    )
    credentials.add_argument("--stdin", required=True, action="store_true")
    credentials.add_argument("--desktop", action="store_true")
    receiver = sub.add_parser("credential-receive", help=argparse.SUPPRESS)
    receiver.add_argument("socket", type=Path)
    args = parser.parse_args()
    config = None
    try:
        if args.command == "credentials":
            result = enroll(json.load(sys.stdin), args.desktop)
        elif args.command == "credential-receive":
            receive(args.socket)
            return 0
        elif args.command == "config" and args.stdin:
            config = Config.model_validate_json(sys.stdin.read())
            atomic_json(args.config, config.model_dump(mode="json"))
            result = {"configured": True}
        else:
            config = Config.load(args.config)
            if args.repository:
                config.repository = args.repository
            if args.read_only:
                config.read_only = True
            if args.command == "config":
                result = config.model_dump(mode="json")
            elif args.command == "init":
                Restic(config).run(["init", "--json"])
                result = {"initialized": True}
            elif args.command == "backup":
                result = backup(config, args.baseline)
            elif args.command == "recover-state":
                result = recover_state(config, args.snapshot)
            elif args.command == "restore":
                if args.destination.exists():
                    raise ValueError("Restore destination must not already exist")
                Restic(config).run(["restore", args.snapshot, "--target", str(args.destination)])
                result = {"staging": str(args.destination), **verify_snapshot(args.destination)}
            elif args.command == "import":
                result = import_bundle(
                    args.bundle,
                    args.home,
                    dict(x.split("=", 1) for x in args.map),
                    args.transcript_only,
                )
            elif args.command == "layout":
                document = json.loads((args.snapshot / "herdr.json").read_text())
                mappings = dict(x.split("=", 1) for x in args.map)
                if args.apply:
                    if not args.space:
                        raise ValueError("Select an explicit target space")
                    result = reopen_layout(document, args.tab, args.space, args.home, mappings)
                else:
                    result = plan_layout(document, args.tab, args.home, mappings)
            elif args.command == "rex-layout":
                archive = read_rex_layout(args.snapshot)
                if args.apply and (not args.session or not args.server):
                    raise ValueError("Select an exact saved Rex session and explicit target server")
                if args.session:
                    matches = [
                        session
                        for session in archive.sessions
                        if session.session_id == args.session
                    ]
                    if len(matches) != 1:
                        raise ValueError("Select exactly one saved Rex session")
                    session = matches[0]
                    result = (
                        recreate_rex_session(config.rex_command or ["rex"], args.server, session)
                        if args.apply
                        else session.model_dump(mode="json")
                    )
                else:
                    result = archive.model_dump(mode="json")
            elif args.command in {"pin", "finish", "release"}:
                key = args.key or f"{config.machine}/{args.agent}/{args.session}"
                with state_lock(config, blocking=True):
                    registry = Registry(config.state_dir / "registry.json")
                    if key not in registry.sessions:
                        raise ValueError("Unknown session identity; run backup first")
                    if args.command == "pin":
                        registry.pin(key, not args.off)
                    elif args.command == "finish":
                        registry.finish(key, time.time())
                    else:
                        registry.release(key, args.task, time.time())
                    registry.save()
                result = {"session": key, "action": args.command}
            elif args.command == "check":
                result = check(
                    config, scheduled=args.scheduled and not args.repository and not args.read_only
                )
            elif args.command == "drill":
                result = drill(
                    config, scheduled=args.scheduled and not args.repository and not args.read_only
                )
            elif args.command == "maintenance":
                result = maintenance(config, args.apply)
                if args.apply and not args.repository:
                    send_heartbeat(config.maintenance_heartbeat_command, "Maintenance")
            elif args.command == "list":
                result = Registry(config.state_dir / "registry.json").sessions
            else:
                path = config.state_dir / "status.json"
                result = json.loads(path.read_text()) if path.exists() else {"last_success": None}
        print(json.dumps(result, indent=2))
    except (
        OSError,
        RuntimeError,
        ValueError,
        KeyError,
        sqlite3.Error,
        subprocess.SubprocessError,
        httpx.HTTPError,
    ) as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        send_heartbeat(failure_command(config, args, exc), "Job failure")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
