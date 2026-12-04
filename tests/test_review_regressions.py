import json
import shutil
import subprocess

import pytest
from test_capture import fixture_config, write_session

from session_recovery.capture import capture, discover, verify_bundle
from session_recovery.workspace import capture_workspace


def test_auth_store_cannot_be_an_attachment(tmp_path):
    c = fixture_config(tmp_path)
    source = write_session(c)
    auth = c.home / ".codex/auth.json"
    auth.write_text("native auth must never be imported")
    with source.open("a") as f:
        f.write(json.dumps({"type": "input_image", "image_url": str(auth)}) + "\n")
    sessions, _ = discover(c)
    with pytest.raises(ValueError, match="credential"):
        capture(c, sessions[0])


def test_nested_json_schema_type_is_not_an_attachment_type(tmp_path):
    c = fixture_config(tmp_path)
    source = write_session(c)
    with source.open("a") as f:
        f.write(json.dumps({"type": {"schema": "object"}}) + "\n")
    capture(c, discover(c)[0][0])


def test_disappeared_dependency_is_carried_into_new_revision(tmp_path):
    c = fixture_config(tmp_path)
    source = write_session(c, "claude")
    child = source.with_suffix("") / "subagents/child.jsonl"
    child.parent.mkdir(parents=True)
    child.write_text('{"type":"message","text":"saved child"}\n')
    session = discover(c)[0][0]
    capture(c, session)
    child.unlink()
    with source.open("a") as f:
        f.write('{"type":"message","text":"new parent turn"}\n')
    bundle = capture(c, session)
    manifest = verify_bundle(bundle)
    restored_child = next(f for f in manifest["files"] if f["source"] == str(child))
    assert (bundle / restored_child["stored"]).read_text().endswith('"saved child"}\n')


def test_child_only_attachment_is_captured(tmp_path):
    c = fixture_config(tmp_path)
    source = write_session(c, "claude")
    asset = c.home / "child-asset.png"
    asset.write_bytes(b"asset")
    child = source.with_suffix("") / "subagents/child.jsonl"
    child.parent.mkdir(parents=True)
    child.write_text(json.dumps({"type": "input_image", "image_url": str(asset)}) + "\n")
    bundle = capture(c, discover(c)[0][0])
    assert any(f["source"] == str(asset) for f in verify_bundle(bundle)["files"])


def test_previous_native_root_disappearance_is_not_complete_discovery(tmp_path):
    c = fixture_config(tmp_path)
    write_session(c)
    assert not discover(c)[1]
    shutil.rmtree(c.home / ".codex/sessions")
    assert discover(c)[1]


def test_staged_only_work_is_captured_and_verified(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", str(root)], capture_output=True, check=True)
    (root / "staged.txt").write_text("staged unfinished work")
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    target = tmp_path / "bundle"
    result = capture_workspace(root, target, 1024)
    assert "staged.txt" in [f["path"] for f in result["files"]]
    from session_recovery.workspace import verify_workspace

    verify_workspace(target)
    (target / "files/staged.txt").unlink()
    with pytest.raises(ValueError):
        verify_workspace(target)


def test_unchanged_workspace_reuses_cache(tmp_path):
    from session_recovery.backup import collect_workspaces

    c = fixture_config(tmp_path)
    root = tmp_path / "artifacts"
    root.mkdir()
    (root / "asset").write_text("stable content")
    c.artifact_roots = [root]
    first, _ = collect_workspaces(c, [])
    second, _ = collect_workspaces(c, [])
    assert first == second
    assert len(list((c.state_dir / "workspace-cache").glob("*/*/workspace.json"))) == 1


def test_memory_symlink_requires_an_allowed_root(tmp_path):
    c = fixture_config(tmp_path)
    source = write_session(c, "claude")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private.txt").write_text("outside allowed capture roots")
    (source.parent / "memory").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="allowed roots"):
        capture(c, discover(c)[0][0])


def test_duplicate_native_id_keeps_both_source_files(tmp_path):
    c = fixture_config(tmp_path)
    source = write_session(c)
    archive = c.home / ".codex/archived_sessions" / source.name
    archive.parent.mkdir(parents=True)
    archive.write_bytes(source.read_bytes())
    with source.open("a") as f:
        f.write('{"type":"message","text":"newer turn"}\n')
    sessions, errors = discover(c)
    assert not errors and len(sessions) == 1
    manifest = verify_bundle(capture(c, sessions[0]))
    assert {str(source), str(archive)}.issubset({f["source"] for f in manifest["files"]})


def test_corrupt_compressed_transcript_is_not_verified(tmp_path):
    c = fixture_config(tmp_path)
    source = write_session(c)
    compressed = source.with_suffix(".jsonl.zst")
    compressed.write_bytes(
        subprocess.check_output(["zstd", "-q", "-c", str(source)]) + b"corrupt trailer"
    )
    source.unlink()
    sessions, _ = discover(c)
    with pytest.raises(ValueError, match="compressed"):
        capture(c, sessions[0])


def test_live_pi_file_identity_protects_native_uuid(tmp_path, monkeypatch):
    import types

    from session_recovery.backup import core_snapshot

    c = fixture_config(tmp_path)
    source = write_session(c, "pi")
    c.herdr_command = ["core"]

    def run(argv, **kwargs):
        method = json.loads(kwargs["input"])["method"]
        result = (
            {"value": {"spaces": []}}
            if method == "doc.get"
            else {
                "terminals": [
                    {
                        "address": "t1",
                        "state": "live",
                        "labels": {
                            "session.agent": "pi",
                            "session.id": str(source),
                            "session.file": str(source),
                        },
                    }
                ]
            }
        )
        if method == "server.status":
            result = {"core": {"id": "fixture-core"}}
        return types.SimpleNamespace(stdout=json.dumps({"id": 1, "result": result}))

    monkeypatch.setattr("session_recovery.backup.subprocess.run", run)
    assert core_snapshot(c)[1] == [f"test/pi/{source.stem}"]


def test_slow_workspace_probe_does_not_abort_native_backup(tmp_path, monkeypatch):
    from session_recovery.backup import collect_workspaces
    from session_recovery.capture import Session

    c = fixture_config(tmp_path)
    root = tmp_path / "repo"
    root.mkdir()

    def slow(*args, **kw):
        raise subprocess.TimeoutExpired(args[0], 10)

    monkeypatch.setattr("session_recovery.backup.subprocess.run", slow)
    _, errors = collect_workspaces(c, [Session("codex", "id", root / "session", str(root), 0)])
    assert errors


def test_search_root_captures_work_even_when_sessions_start_in_home(tmp_path):
    from session_recovery.backup import collect_workspaces

    c = fixture_config(tmp_path)
    parent = tmp_path / "projects"
    repo = parent / "new-project"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    (repo / "work.txt").write_text("unfinished")
    c.workspace_search_roots = [parent]
    index, errors = collect_workspaces(c, [])
    assert not errors
    assert next(iter(index.values()))["root"] == str(repo)


def test_native_child_symlink_keeps_its_content_without_becoming_a_session(tmp_path):
    c = fixture_config(tmp_path)
    source = write_session(c, "claude")
    target = c.home / "shared-child.jsonl"
    target.write_text('{"type":"message","text":"shared branch"}\n')
    child = source.with_suffix("") / "subagents/agent-child.jsonl"
    child.parent.mkdir(parents=True)
    child.symlink_to(target)
    sessions, errors = discover(c)
    assert errors == []
    manifest = verify_bundle(capture(c, sessions[0]))
    assert any(f["source"] == str(child) for f in manifest["files"])


def test_search_root_does_not_treat_empty_git_remnants_as_a_repository(tmp_path):
    from session_recovery.backup import collect_workspaces

    c = fixture_config(tmp_path)
    projects = tmp_path / "projects"
    (projects / "old-folder/.git").mkdir(parents=True)
    c.workspace_search_roots = [projects]
    index, errors = collect_workspaces(c, [])
    assert index == {}
    assert errors == []
