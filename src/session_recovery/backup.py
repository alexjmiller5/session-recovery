import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import httpx

from .capture import capture, discover, verify_bundle
from .heartbeat import send_heartbeat
from .registry import Registry, atomic_json, protected_keys
from .restic import Restic
from .rex_layout import SNAPSHOT as REX_SNAPSHOT
from .rex_layout import capture_rex_layout
from .tasks import read_tasks, reconcile
from .workspace import capture_workspace, evicted, verify_workspace


def collect_workspaces(config, sessions):
    # Only the atomic index write publishes new revisions. Roll back this pass
    # if the disk fills while writing the index itself.
    pending = []
    index_path = config.state_dir / "workspaces.json"
    index = json.loads(index_path.read_text()) if index_path.exists() else {}
    roots = {str(p): False for p in config.workspace_roots}
    roots.update({str(p): True for p in config.artifact_roots})
    errors = []
    unavailable = []
    for directory in config.workspace_search_roots:
        try:
            result = subprocess.run(
                [sys.executable, "-m", "session_recovery.workspace", str(directory)],
                capture_output=True,
                text=True,
                check=True,
                timeout=10,
            )
            for root in json.loads(result.stdout):
                roots.setdefault(root, False)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            unavailable.append(directory.absolute())
            errors.append(f"Workspace search root unavailable: {directory} ({type(exc).__name__})")

    def under_unavailable_root(path):
        return any(Path(path).absolute().is_relative_to(root) for root in unavailable)

    for cwd in {s.cwd for s in sessions if s.cwd and config.session_workspaces}:
        if not under_unavailable_root(cwd) and Path(cwd).is_dir():
            try:
                result = subprocess.run(
                    ["git", "-C", cwd, "rev-parse", "--show-toplevel"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                errors.append(f"Workspace probe unavailable: {cwd}")
                continue
            if result.returncode == 0:
                roots.setdefault(result.stdout.strip(), False)
    for root, artifacts in roots.items():
        if under_unavailable_root(root):
            continue
        source = Path(root)
        identifier = hashlib.sha256(root.encode()).hexdigest()
        if not source.is_dir() or config.state_dir.resolve().is_relative_to(source.resolve()):
            errors.append(f"Workspace unavailable or contains recovery state: {root}")
            continue
        relative = f"workspace-cache/{identifier}/{uuid.uuid4().hex}"
        target = config.state_dir / relative
        created = False
        try:
            previous = index.get(identifier)
            prior_path = config.state_dir / previous["bundle"] if previous else None
            prior = verify_workspace(prior_path) if previous else None
            target.mkdir(parents=True, mode=0o700)
            created = True
            result = capture_workspace(
                source,
                target,
                config.max_file_bytes,
                artifacts,
                previous=prior_path,
                hashes={f["path"]: f["sha256"] for f in prior["files"]} if prior else {},
            )
            if result["errors"]:
                errors.append(f"Workspace incomplete: {root}: {result['errors'][:5]}")
            else:
                if previous:
                    current_paths = {f["path"] for f in result["files"]}
                    for entry in prior["files"]:
                        if entry["path"] not in current_paths:
                            dest = target / "files" / entry["path"]
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            os.link(prior_path / "files" / entry["path"], dest)
                            result["files"].append(entry)
                    result["files"].sort(key=lambda f: f["path"])
                    atomic_json(target / "workspace.json", result)
                    if result == prior:
                        continue
                verify_workspace(target)
                index[identifier] = {"root": root, "bundle": relative}
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            reason = (
                "Git metadata not downloaded locally"
                if evicted(source / ".git/HEAD")
                else type(exc).__name__
            )
            errors.append(f"Workspace capture failed: {root} ({reason})")
        finally:
            if created:
                if index.get(identifier, {}).get("bundle") == relative:
                    pending.append(target)
                else:
                    shutil.rmtree(target)
    try:
        atomic_json(index_path, index)
    except OSError:
        # Atomic replacement is the last I/O in a non-durable write. Never
        # roll back on an asynchronous interrupt after publication.
        for target in pending:
            shutil.rmtree(target)
        raise
    return index, errors


@contextmanager
def state_lock(config, name="lock", *, blocking=False):
    config.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (config.state_dir / name).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def backup(config, baseline=False, blocking=False):
    # The collector owns the bundle cache and snapshot, not the session registry.
    with state_lock(config, "backup.lock", blocking=blocking):
        status = _backup(config, baseline)
        trim_restic_cache(config)
        return status


def trim_restic_cache(config):
    # Restic regenerates its cache on demand; clearing it under the backup lock bounds growth.
    cache = config.state_dir / "restic-cache"
    if cache.is_symlink() or not cache.is_dir():
        return 0
    size = sum(f.lstat().st_size for f in cache.rglob("*") if f.is_file() and not f.is_symlink())
    if size <= config.restic_cache_max_bytes:
        return 0
    shutil.rmtree(cache)
    return size


def _backup(config, baseline):
    restic = Restic(config)
    registry_path = config.state_dir / "registry.json"
    if not registry_path.exists() and restic.snapshots():
        raise ValueError("Existing repository without local registry: run recover-state first")
    registry = Registry(registry_path)
    sessions, errors = discover(config)
    tasks = None
    try:
        tasks = read_tasks(config)
    except (
        OSError,
        RuntimeError,
        ValueError,
        KeyError,
        sqlite3.Error,
        subprocess.SubprocessError,
        httpx.HTTPError,
    ) as exc:
        task_state = {"missing": [], "errors": [type(exc).__name__]}
        errors.append("Task inventory unavailable; existing protection retained")
    captured = {}
    verified = {}
    for session in sessions:
        key = session.key(config.machine)
        try:
            previous = registry.sessions.get(key, {}).get("bundle")
            captured[key] = capture(
                config,
                session,
                config.state_dir / previous if previous else None,
                verified=verified,
            )
        except (
            OSError,
            RuntimeError,
            ValueError,
            KeyError,
            sqlite3.Error,
            subprocess.SubprocessError,
            httpx.HTTPError,
        ) as exc:
            errors.append(f"{key}: {exc}")
    dependencies = []
    native_db = config.home / ".codex/state_5.sqlite"
    if native_db.exists():
        con = sqlite3.connect(native_db.as_uri() + "?mode=ro", uri=True)
        try:
            if con.execute(
                "SELECT 1 FROM sqlite_master WHERE name='thread_spawn_edges'"
            ).fetchone():
                dependencies = con.execute(
                    "SELECT parent_thread_id,child_thread_id FROM thread_spawn_edges"
                ).fetchall()
        finally:
            con.close()
    now = time.time()
    workspaces, workspace_errors = collect_workspaces(config, sessions)
    errors.extend(workspace_errors)
    status_path = config.state_dir / "status.json"
    old_status = json.loads(status_path.read_text()) if status_path.exists() else {}
    baseline_until = max(
        old_status.get("baseline_until", 0),
        now + 90 * 86400 if baseline or not old_status.get("last_success") else 0,
    )
    with state_lock(config, blocking=True):
        # Re-read under the write lock so an overlapping finish, pin or release survives.
        registry = Registry(registry_path)
        for session in sessions:
            key = session.key(config.machine)
            entry = registry.observe(key, session.activity)
            if key in captured:
                entry["bundle"] = str(captured[key].relative_to(config.state_dir))
        if tasks is not None:
            try:
                task_state = reconcile(registry, tasks)
                errors.extend(task_state["errors"])
            except (ValueError, KeyError, TypeError) as exc:
                task_state = {"missing": [], "errors": [type(exc).__name__]}
                errors.append("Task inventory unavailable; existing protection retained")
        for entry in registry.sessions.values():
            # No terminal reports live sessions any more; drop stale protection flags.
            entry.pop("live", None)
        for parent_id, child_id in dependencies:
            parent = f"{config.machine}/codex/{parent_id}"
            child = f"{config.machine}/codex/{child_id}"
            if parent in registry.sessions:
                children = registry.sessions[parent].setdefault("dependencies", [])
                if child not in children:
                    children.append(child)
        registry.save()
    snapshot = config.state_dir / "snapshot"
    # Only this owned materialized view is rebuilt; original/immutable bundles remain.
    if snapshot.exists():
        shutil.rmtree(snapshot)
    snapshot.mkdir(mode=0o700)
    (snapshot / "bundles").mkdir(mode=0o700)
    selected = {}
    protection = protected_keys(registry.sessions, now, config.recent_days, config.release_days)
    for key, entry in registry.sessions.items():
        if key not in protection and now > baseline_until and not errors:
            continue
        if not entry.get("bundle"):
            errors.append(f"{key}: no recoverable bundle")
            continue
        source = config.state_dir / entry["bundle"]
        try:
            if source not in verified:
                verify_bundle(source)
        except (OSError, ValueError):
            # Loss of a cached bundle must not convert permanent protection into expiry.
            raise ValueError(
                "Protected bundle unavailable; run recover-state before backup"
            ) from None
        identifier = hashlib.sha256(key.encode()).hexdigest()
        target = snapshot / "bundles" / identifier
        shutil.copytree(source, target, copy_function=os.link)
        selected[key] = {**entry, "bundle": f"bundles/{identifier}"}
    atomic_json(snapshot / "registry.json", selected)
    for identifier, entry in workspaces.items():
        source = config.state_dir / entry["bundle"]
        if not source.is_dir():
            raise ValueError("Protected workspace unavailable; run recover-state before backup")
        verify_workspace(source)
        shutil.copytree(source, snapshot / "workspaces" / identifier, copy_function=os.link)
    if config.rex_command:
        try:
            rex = capture_rex_layout(config.rex_command)
            atomic_json(snapshot / REX_SNAPSHOT, rex.model_dump(mode="json"))
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            errors.append("Rex layout inventory unavailable; consult an earlier snapshot")
    coverage = {
        "missing_task_sessions": task_state["missing"],
        "errors": errors,
        "complete": not errors,
        "task_coverage_scope": "local native inventory; unresolved links require cross-host audit",
        "external_session_refs": task_state.get("external_refs", []),
        "baseline_until": baseline_until,
    }
    atomic_json(snapshot / "coverage.json", coverage)
    output = restic.run(
        ["backup", "--json", "--host", config.machine, "--tag", "session-recovery", "."],
        cwd=snapshot,
    )
    summaries = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    summary = next((x for x in reversed(summaries) if x.get("message_type") == "summary"), {})
    if not summary.get("snapshot_id"):
        raise ValueError("Restic did not return a committed snapshot")
    status = {
        **coverage,
        "snapshot_id": summary["snapshot_id"],
        "last_success": time.time(),
        "coverage_complete": coverage["complete"],
        "incomplete_runs": 0 if coverage["complete"] else old_status.get("incomplete_runs", 0) + 1,
        "protected": len(selected),
    }
    atomic_json(status_path, status)
    compact_cache(config, registry.sessions, workspaces)
    send_heartbeat(config.heartbeat_command, "Snapshot")
    if status["coverage_complete"]:
        send_heartbeat(config.coverage_heartbeat_command, "Coverage")
    elif status["incomplete_runs"] >= config.coverage_failure_threshold:
        send_heartbeat(config.coverage_failure_command, "Incomplete coverage")
    return status


def recover_state(config, snapshot="latest"):
    with (
        state_lock(config, "backup.lock"),
        state_lock(config),
        tempfile.TemporaryDirectory(dir=config.state_dir) as temporary,
    ):
        root = Path(temporary)
        Restic(config).run(["restore", snapshot, "--target", str(root)])
        entries = json.loads((root / "registry.json").read_text())
        current = Registry(config.state_dir / "registry.json")
        for key, entry in entries.items():
            source = root / entry["bundle"]
            if not source.resolve().is_relative_to(root.resolve()):
                raise ValueError("Invalid recovery bundle path")
            verify_bundle(source)
            identifier = hashlib.sha256(key.encode()).hexdigest()
            target = config.state_dir / "recovered" / identifier / uuid.uuid4().hex
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copytree(source, target)
            entry["bundle"] = str(target.relative_to(config.state_dir))
            if key not in current.sessions:
                current.sessions[key] = entry
            else:
                local = current.sessions[key]
                try:
                    verify_bundle(config.state_dir / local["bundle"])
                except (OSError, ValueError, KeyError):
                    local["bundle"] = entry["bundle"]
                for task_id, protection in entry["tasks"].items():
                    local["tasks"].setdefault(task_id, protection)
        current.save()
        workspace_index = config.state_dir / "workspaces.json"
        workspaces = json.loads(workspace_index.read_text()) if workspace_index.exists() else {}
        for source in (root / "workspaces").glob("*"):
            if source.name in workspaces:
                try:
                    verify_workspace(config.state_dir / workspaces[source.name]["bundle"])
                except (ValueError, OSError):
                    pass
                else:
                    continue
            verify_workspace(source)
            target = config.state_dir / "workspace-cache" / source.name / uuid.uuid4().hex
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(source, target)
            document = json.loads((source / "workspace.json").read_text())
            workspaces[source.name] = {
                "root": document["root"],
                "bundle": str(target.relative_to(config.state_dir)),
            }
        atomic_json(config.state_dir / "workspaces.json", workspaces)
        coverage = json.loads((root / "coverage.json").read_text())
        atomic_json(
            config.state_dir / "status.json",
            {"baseline_until": coverage.get("baseline_until", 0)},
        )
    return {"recovered": len(entries)}


def compact_cache(config, sessions, workspaces):
    # A committed encrypted snapshot owns history; local cache keeps current revisions only.
    keep = {
        str((config.state_dir / x["bundle"]).resolve())
        for x in [*sessions.values(), *workspaces.values()]
        if x.get("bundle")
    }
    for namespace in ["bundles", "workspace-cache", "recovered"]:
        base = config.state_dir / namespace
        if not base.exists():
            continue
        for parent in base.iterdir():
            if parent.is_symlink() or not parent.is_dir():
                continue
            for revision in parent.iterdir():
                if revision.is_symlink() or not revision.is_dir():
                    continue
                try:
                    uuid.UUID(revision.name)
                except ValueError:
                    continue
                if str(revision.resolve()) not in keep:
                    shutil.rmtree(revision)
