import json
import tempfile
import time
from pathlib import Path

from .backup import backup, state_lock
from .capture import verify_bundle
from .heartbeat import send_heartbeat
from .registry import atomic_json
from .restic import Restic
from .workspace import verify_workspace


def verification(config, kind):
    path = config.state_dir / "verification.json"
    with state_lock(config, "verification.lock", blocking=True):
        value = json.loads(path.read_text()) if path.exists() else {}
        value[kind] = time.time()
        atomic_json(path, value, durable=True)


def check(config, *, scheduled=False):
    args = ["check", "--read-data-subset=5%", "--no-cache"]
    for key, value in config.integrity_backend_options.items():
        args.extend(["--option", f"{key}={value}"])
    Restic(config).run(args, retry_lock="15m")
    verification(config, "checked_at")
    if scheduled:
        send_heartbeat(config.integrity_heartbeat_command, "Scheduled integrity check")
    return {"integrity": "passed"}


def drill(config, *, scheduled=False):
    with tempfile.TemporaryDirectory(dir=config.state_dir) as temporary:
        root = Path(temporary)
        Restic(config).run(["restore", "latest", "--target", str(root)])
        registry = json.loads((root / "registry.json").read_text())
        for entry in registry.values():
            source = root / entry["bundle"]
            if not source.resolve().is_relative_to(root.resolve()):
                raise ValueError("Unsafe restored bundle path")
            verify_bundle(source)
        for workspace in (root / "workspaces").glob("*"):
            verify_workspace(workspace)
    verification(config, "restored_at")
    if scheduled:
        send_heartbeat(config.drill_heartbeat_command, "Scheduled restore")
    return {"archive_restore": "passed", "sessions": len(registry)}


def maintenance(config, apply=False):
    if apply and not config.pruning_enabled:
        raise ValueError("Pruning is disabled")
    path = config.state_dir / "verification.json"
    evidence = json.loads(path.read_text()) if path.exists() else {}
    if apply and (
        time.time() - evidence.get("restored_at", 0) > 32 * 86400
        or time.time() - evidence.get("checked_at", 0) > 8 * 86400
    ):
        raise ValueError("Recent restore and integrity verification required")
    args = [
        "forget",
        "--tag",
        "session-recovery",
        "--keep-within",
        "1d",
        "--keep-hourly",
        "168",
        "--keep-daily",
        "90",
        "--group-by",
        "host,paths",
    ]
    if not apply:
        return {"apply": False, "restic_args": args + ["--dry-run"]}
    fresh = backup(config, blocking=True)
    if not fresh["coverage_complete"]:
        raise ValueError("Incomplete fresh discovery blocks maintenance")
    restic = Restic(config)
    # A killed backup leaves its lock behind and prune needs an exclusive one; unlock drops stale locks only.
    restic.run(["unlock"])
    restic.run(args + ["--prune"])
    check(config)
    return {"pruned": True}
