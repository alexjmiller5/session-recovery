import json
import os

import pytest
from test_capture import fixture_config, write_session

from session_recovery.backup import backup, recover_state
from session_recovery.restic import Restic


def test_workspace_discovery_timeout_preserves_the_previous_bundle(tmp_path, monkeypatch):
    import subprocess
    import sys
    from importlib import import_module
    from types import SimpleNamespace

    collector = import_module("session_recovery.backup")
    c = fixture_config(tmp_path)
    blocked = tmp_path / "blocked"
    healthy = tmp_path / "healthy"
    for parent in (blocked, healthy):
        root = parent / "worktree"
        root.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (root / "unfinished.txt").write_text("unsaved work")
    c.state_dir.mkdir(parents=True, exist_ok=True)
    c.workspace_search_roots = [blocked, healthy]
    previous, errors = collector.collect_workspaces(c, [])
    assert not errors
    old = next(entry for entry in previous.values() if entry["root"] == str(blocked / "worktree"))
    (healthy / "worktree" / "unfinished.txt").write_text("new work")
    real_run = subprocess.run

    def run(argv, **kwargs):
        if argv[0] == sys.executable and argv[-1] == str(blocked):
            assert kwargs["timeout"] > 0
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        if argv[:3] == ["git", "-C", str(blocked / "worktree")]:
            pytest.fail("folder already timed out")
        return real_run(argv, **kwargs)

    monkeypatch.setattr(collector.subprocess, "run", run)
    current, errors = collector.collect_workspaces(
        c, [SimpleNamespace(cwd=str(blocked / "worktree"))]
    )

    assert errors == [f"Workspace search root unavailable: {blocked} (TimeoutExpired)"]
    assert old in current.values()
    updated = next(
        entry for entry in current.values() if entry["root"] == str(healthy / "worktree")
    )
    assert (c.state_dir / updated["bundle"] / "files" / "unfinished.txt").read_text() == "new work"


@pytest.fixture
def configured(tmp_path, monkeypatch):
    monkeypatch.setenv("RESTIC_PASSWORD", "test-password-not-a-credential")
    c = fixture_config(tmp_path)
    c.restic = os.environ.get("TEST_RESTIC", "restic")
    tasks = tmp_path / "tasks.json"
    tasks.write_text("[]")
    c.tasks_command = ["/bin/cat", str(tasks)]
    Restic(c).run(["init", "--json"])
    return c, tasks


def test_encrypted_restore_and_disappeared_source_carry_forward(configured, tmp_path):
    c, tasks = configured
    source = write_session(c)
    sid = source.stem
    tasks.write_text(
        json.dumps([{"id": "task", "status": "Completed", "agent_sessions": f"codex resume {sid}"}])
    )
    first = backup(c)
    assert first["snapshot_id"]
    source.unlink()
    second = backup(c)
    assert second["protected"] == 1
    assert first["snapshot_id"] != second["snapshot_id"]
    destination = tmp_path / "restored"
    Restic(c).run(["restore", second["snapshot_id"], "--target", str(destination)])
    registry = json.loads((destination / "registry.json").read_text())
    assert registry[f"test/codex/{sid}"]["tasks"]["task"]["released_at"] is None
    assert list(destination.glob("bundles/*/manifest.json"))


def test_failed_task_query_preserves_backup_and_blocks_cleanup(configured):
    c, _tasks = configured
    write_session(c)
    backup(c)
    c.tasks_command = ["/usr/bin/false"]
    result = backup(c)
    assert result["snapshot_id"]
    assert result["coverage_complete"] is False
    assert result["errors"]


def test_backup_allows_registry_writes_during_capture_and_upload(configured, monkeypatch):
    from importlib import import_module

    from session_recovery.registry import Registry

    collector = import_module("session_recovery.backup")
    c, _ = configured
    source = write_session(c)
    backup(c)
    path = c.state_dir / "registry.json"
    key = f"test/codex/{source.stem}"
    source.touch()
    capture = collector.capture
    run = Restic.run

    def finish_while_capturing(*args, **kwargs):
        with collector.state_lock(c):
            registry = Registry(path)
            registry.finish(key, source.stat().st_mtime + 1)
            registry.save()
        return capture(*args, **kwargs)

    def pin_while_uploading(restic, args, **kwargs):
        if args[0] == "backup":
            with pytest.raises(BlockingIOError):
                backup(c)
            with collector.state_lock(c):
                registry = Registry(path)
                assert registry.sessions[key]["finished_at"] is not None
                registry.pin(key, True)
                registry.save()
        return run(restic, args, **kwargs)

    monkeypatch.setattr(collector, "capture", finish_while_capturing)
    monkeypatch.setattr(Restic, "run", pin_while_uploading)
    backup(c)
    entry = Registry(path).sessions[key]
    assert entry["finished_at"] is not None
    assert entry["pinned"]


def test_unchanged_bundle_is_hashed_once_per_backup(configured, monkeypatch):
    from collections import Counter
    from importlib import import_module

    c, _ = configured
    write_session(c)
    backup(c)
    capture_module = import_module("session_recovery.capture")
    digest = capture_module.digest
    reads = Counter()

    def track(path):
        reads[path] += 1
        return digest(path)

    monkeypatch.setattr(capture_module, "digest", track)
    backup(c)
    assert reads and max(reads.values()) == 1


def test_missing_registry_refuses_to_replace_existing_repository(configured):
    c, _ = configured
    write_session(c)
    backup(c)
    (c.state_dir / "registry.json").unlink()
    with pytest.raises(ValueError, match="recover-state"):
        backup(c)


def test_recover_state_uses_offsite_bundles(configured, tmp_path):
    c, _ = configured
    write_session(c)
    backup(c)
    c.state_dir = tmp_path / "replacement-state"
    recover_state(c)
    result = backup(c)
    assert result["protected"] == 1


def test_configured_workspace_is_present_in_offsite_restore(configured, tmp_path):
    import subprocess

    c, _ = configured
    root = tmp_path / "work"
    root.mkdir()
    subprocess.run(["git", "init", str(root)], check=True, capture_output=True)
    (root / "unfinished.txt").write_text("must survive the fire")
    c.workspace_roots = [root]
    backup(c)
    destination = tmp_path / "restored"
    Restic(c).run(["restore", "latest", "--target", str(destination)])
    assert (
        next(destination.glob("workspaces/*/files/unfinished.txt")).read_text()
        == "must survive the fire"
    )


def test_recover_state_repairs_missing_cached_bundle_without_losing_pins(configured):
    import shutil

    from session_recovery.registry import Registry

    c, _ = configured
    source = write_session(c)
    backup(c)
    registry = Registry(c.state_dir / "registry.json")
    key = next(iter(registry.sessions))
    registry.pin(key, True)
    shutil.rmtree(c.state_dir / registry.sessions[key]["bundle"])
    registry.save()
    source.unlink()
    recover_state(c)
    result = backup(c)
    assert result["protected"] == 1
    assert Registry(c.state_dir / "registry.json").sessions[key]["pinned"] is True


def test_explicit_environment_credential_overrides_configured_command(configured):
    c, _ = configured
    c.environment_commands = {"RESTIC_PASSWORD": ["/usr/bin/false"]}
    assert Restic(c).snapshots() == []


def test_first_success_is_a_full_baseline_even_for_old_unlinked_sessions(configured):
    import time

    c, _ = configured
    source = write_session(c)
    old = time.time() - 400 * 86400
    os.utime(source, (old, old))
    assert backup(c)["protected"] == 1


def test_offsite_recovery_repairs_damaged_workspace_cache(configured, tmp_path):
    from session_recovery.workspace import verify_workspace

    c, _ = configured
    root = tmp_path / "artifacts"
    root.mkdir()
    (root / "asset").write_text("recoverable asset")
    c.artifact_roots = [root]
    backup(c)
    index = json.loads((c.state_dir / "workspaces.json").read_text())
    entry = next(iter(index.values()))
    (c.state_dir / entry["bundle"] / "files/asset").unlink()
    recover_state(c)
    index = json.loads((c.state_dir / "workspaces.json").read_text())
    assert verify_workspace(c.state_dir / next(iter(index.values()))["bundle"])["files"]


def test_blocked_git_cannot_prevent_offsite_native_backup(configured, tmp_path, monkeypatch):
    import sys

    from session_recovery import workspace

    c, _ = configured
    source = write_session(c)
    rows = [json.loads(line) for line in source.read_text().splitlines()]
    rows[0]["payload"]["cwd"] = str(tmp_path / "unavailable-cwd")
    source.write_text("".join(json.dumps(row) + "\n" for row in rows))
    root = tmp_path / "working-project"
    root.mkdir()
    c.workspace_roots = [root]
    tools = tmp_path / "tools"
    tools.mkdir()
    git = tools / "git"
    git.write_text("#!" + sys.executable + "\nimport time\ntime.sleep(2)\n")
    git.chmod(0o700)
    monkeypatch.setenv("PATH", str(tools) + os.pathsep + os.environ["PATH"])
    monkeypatch.setattr(workspace, "GIT_TIMEOUT", 0.05, raising=False)
    result = backup(c)
    assert result["snapshot_id"]
    assert result["coverage_complete"] is False
    assert any("Workspace capture failed" in e for e in result["errors"])


def test_artifact_backup_excludes_build_caches_and_symlinks(configured, tmp_path):
    c, _ = configured
    root = tmp_path / "scratch"
    cache = root / "out/CompilationCache.noindex"
    cache.mkdir(parents=True)
    (cache / "data.v1").write_bytes(b"cache" * 200)
    (root / "handoff.md").write_text("resume here")
    (root / "handoff-link").symlink_to("handoff.md")
    c.artifact_roots = [root]
    c.max_file_bytes = 100

    assert backup(c)["coverage_complete"]
    index = json.loads((c.state_dir / "workspaces.json").read_text())
    bundle = c.state_dir / next(iter(index.values()))["bundle"]
    assert (bundle / "files/handoff.md").read_text() == "resume here"
    manifest = json.loads((bundle / "workspace.json").read_text())
    assert set(manifest["excluded"]) == {"handoff-link", "out/CompilationCache.noindex"}


def test_oversized_regular_artifact_still_reports_incomplete_coverage(configured, tmp_path):
    c, _ = configured
    root = tmp_path / "scratch"
    root.mkdir()
    (root / "handoff.zip").write_bytes(b"x" * 101)
    c.artifact_roots = [root]
    c.max_file_bytes = 100

    assert not backup(c)["coverage_complete"]


def test_coverage_heartbeat_requires_complete_snapshot(configured, tmp_path):
    c, _ = configured
    write_session(c)
    snapshot = tmp_path / "snapshot-monitor"
    coverage = tmp_path / "coverage-monitor"
    degraded = tmp_path / "degraded-monitor"
    c.heartbeat_command = ["/usr/bin/touch", str(snapshot)]
    c.coverage_heartbeat_command = ["/usr/bin/touch", str(coverage)]
    c.coverage_failure_command = ["/usr/bin/touch", str(degraded)]

    assert backup(c)["coverage_complete"]
    assert snapshot.exists()
    assert coverage.exists()
    assert not degraded.exists()

    snapshot.unlink()
    coverage.unlink()
    c.tasks_command = ["/usr/bin/false"]
    assert not backup(c)["coverage_complete"]
    assert snapshot.exists()
    assert not coverage.exists()
    assert degraded.exists()


def test_disk_full_retry_restores_last_workspace_without_piling_up(
    configured, tmp_path, monkeypatch
):
    import errno

    from session_recovery import workspace

    c, _ = configured
    root = tmp_path / "scratch"
    root.mkdir()
    c.artifact_roots = [root]
    (root / "draft").write_text("original")
    backup(c)
    (root / "draft").write_text("changed")

    def disk_full(source, target, **kwargs):
        from pathlib import Path

        Path(target).write_bytes(b"partial")
        raise OSError(errno.ENOSPC, "disk full")

    with monkeypatch.context() as patch:
        patch.setattr(workspace.shutil, "copyfile", disk_full)

        def unavailable(*args, **kwargs):
            raise ValueError("upload unavailable")

        patch.setattr(Restic, "run", unavailable)
        for _ in range(2):
            with pytest.raises(ValueError, match="upload unavailable"):
                backup(c)
            assert len(list((c.state_dir / "workspace-cache").glob("*/*"))) == 1
    (root / "draft").unlink()
    result = backup(c)
    destination = tmp_path / "restored"
    Restic(c).run(["restore", result["snapshot_id"], "--target", str(destination)])
    assert next(destination.glob("workspaces/*/files/draft")).read_text() == "original"


def test_workspace_index_failure_and_reuse(tmp_path, monkeypatch):
    from importlib import import_module

    collector = import_module("session_recovery.backup")
    c = fixture_config(tmp_path)
    root = tmp_path / "scratch"
    root.mkdir()
    c.artifact_roots = [root]
    (root / "draft").write_text("original")
    first, _ = collector.collect_workspaces(c, [])
    old = c.state_dir / next(iter(first.values()))["bundle"]
    (root / "new").write_text("next")
    write = collector.atomic_json

    def fail_index(path, value):
        if path.name == "workspaces.json":
            raise OSError("disk full")
        write(path, value)

    with monkeypatch.context() as patch:
        patch.setattr(collector, "atomic_json", fail_index)
        with pytest.raises(OSError):
            collector.collect_workspaces(c, [])
    assert list((c.state_dir / "workspace-cache").glob("*/*")) == [old]
    second, errors = collector.collect_workspaces(c, [])
    assert not errors
    new = c.state_dir / next(iter(second.values()))["bundle"]
    assert (new / "files/draft").samefile(old / "files/draft")
    (root / "draft").write_text("edited")
    assert (new / "files/draft").read_text() == "original"


def test_artifact_build_outputs_and_incomplete_capture(tmp_path):
    from session_recovery.backup import collect_workspaces

    c = fixture_config(tmp_path)
    root = tmp_path / "scratch"
    root.mkdir()
    c.artifact_roots = [root]
    c.max_file_bytes = 10
    (root / "large").write_bytes(b"x" * 20)
    assert collect_workspaces(c, [])[1]
    assert not list((c.state_dir / "workspace-cache").glob("*/*"))
    (root / "large").unlink()
    for name in ["run.xcresult", "ModuleCache.noindex", "Build/Intermediates.noindex"]:
        folder = root / name
        folder.mkdir(parents=True)
        (folder / "large").write_bytes(b"x" * 20)
    (root / "work.swift").write_text("draft")
    index, errors = collect_workspaces(c, [])
    assert not errors
    assert (c.state_dir / next(iter(index.values()))["bundle"] / "files/work.swift").exists()


def test_swift_scratch_build_skips_generated_objects_only(tmp_path):
    from session_recovery.backup import collect_workspaces

    c = fixture_config(tmp_path)
    root = tmp_path / "scratch"
    c.artifact_roots = [root]
    out = root / "work/out"
    obj = out / "arm64-apple-macosx/debug/Module.build"
    obj.mkdir(parents=True)
    (obj / "main.swift.o").write_bytes(b"object")
    (out / "build.db").write_bytes(b"db")
    (out / "handoff.md").write_text("keep")
    (root / "draft.build").mkdir()
    (root / "draft.build/main.swift").write_text("source")
    index, errors = collect_workspaces(c, [])
    assert not errors
    files = c.state_dir / next(iter(index.values()))["bundle"] / "files"
    assert not (files / obj.relative_to(root) / "main.swift.o").exists()
    assert (files / "work/out/handoff.md").is_file()
    assert (files / "draft.build/main.swift").is_file()


@pytest.mark.parametrize("native", [True, False])
def test_interrupt_after_atomic_publish_preserves_cache(tmp_path, monkeypatch, native):
    from importlib import import_module

    from session_recovery.workspace import verify_workspace

    module = import_module("session_recovery.capture" if native else "session_recovery.backup")
    c = fixture_config(tmp_path)
    root = tmp_path / "scratch"
    root.mkdir()
    (root / "work").write_text("draft")
    c.artifact_roots = [root]
    write_session(c)
    write = module.atomic_json

    def interrupt(path, value):
        write(path, value)
        if path.name in {"latest.json", "workspaces.json"}:
            raise KeyboardInterrupt

    monkeypatch.setattr(module, "atomic_json", interrupt)
    with pytest.raises(KeyboardInterrupt):
        if native:
            module.capture(c, module.discover(c)[0][0])
        else:
            module.collect_workspaces(c, [])
    if native:
        pointer = next(c.state_dir.glob("bundles/*/latest.json"))
        module.verify_bundle(pointer.parent / json.loads(pointer.read_text())["revision"])
    else:
        index = json.loads((c.state_dir / "workspaces.json").read_text())
        verify_workspace(c.state_dir / next(iter(index.values()))["bundle"])


def test_incomplete_coverage_alerts_after_the_configured_consecutive_runs(configured, tmp_path):
    c, _ = configured
    write_session(c)
    degraded = tmp_path / "degraded-monitor"
    c.coverage_failure_command = ["/usr/bin/touch", str(degraded)]
    c.coverage_failure_threshold = 2
    healthy = c.tasks_command
    c.tasks_command = ["/usr/bin/false"]

    assert backup(c)["incomplete_runs"] == 1
    assert not degraded.exists()
    assert backup(c)["incomplete_runs"] == 2
    assert degraded.exists()

    degraded.unlink()
    c.tasks_command = healthy
    assert backup(c)["incomplete_runs"] == 0
    c.tasks_command = ["/usr/bin/false"]
    assert backup(c)["incomplete_runs"] == 1
    assert not degraded.exists()


def test_cloud_evicted_git_metadata_is_reported_distinctly(configured, tmp_path, monkeypatch):
    from session_recovery import backup as module

    c, _ = configured
    root = tmp_path / "evicted"
    root.mkdir()
    c.workspace_roots = [root]
    monkeypatch.setattr(module, "evicted", lambda path: path == root / ".git/HEAD")

    errors = backup(c)["errors"]
    assert errors == [f"Workspace capture failed: {root} (Git metadata not downloaded locally)"]


def test_session_workspaces_can_be_disabled(tmp_path):
    import subprocess
    from types import SimpleNamespace

    from session_recovery.backup import collect_workspaces

    c = fixture_config(tmp_path)
    root = tmp_path / "worktree"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    c.state_dir.mkdir(parents=True, exist_ok=True)
    sessions = [SimpleNamespace(cwd=str(root))]
    assert collect_workspaces(c, sessions)[0]
    c.state_dir = tmp_path / "fresh-state"
    c.state_dir.mkdir()
    c.session_workspaces = False
    assert collect_workspaces(c, sessions) == ({}, [])
