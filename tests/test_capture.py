import json
import sqlite3

import pytest

from session_recovery.capture import capture, discover, verify_bundle
from session_recovery.config import Config


def fixture_config(tmp_path):
    return Config(
        machine="test",
        home=tmp_path / "home",
        state_dir=tmp_path / "state",
        repository=str(tmp_path / "repo"),
        herdr_command=[],
    )


def write_session(config, agent="codex", sid="00000000-0000-4000-8000-000000000001"):
    roots = {
        "codex": ".codex/sessions/2026",
        "claude": ".claude/projects/project",
        "pi": ".pi/agent/sessions/project",
    }
    p = config.home / roots[agent] / (sid + ".jsonl")
    p.parent.mkdir(parents=True, exist_ok=True)
    meta = {"id": sid, "cwd": str(config.home), "timestamp": "2026-01-01T00:00:00Z"}
    row = (
        {"type": "session_meta", "payload": meta}
        if agent == "codex"
        else (
            {"type": "session", **meta}
            if agent == "pi"
            else {"sessionId": sid, "cwd": str(config.home)}
        )
    )
    p.write_text(json.dumps(row) + "\n")
    return p


@pytest.mark.parametrize("agent", ["codex", "claude", "pi"])
def test_native_bundle_has_complete_records_and_no_auth(tmp_path, agent):
    c = fixture_config(tmp_path)
    p = write_session(c, agent)
    with p.open("a") as f:
        f.write('{"type":"message","text":"last saved turn"}\n{"unfinished":')
    (c.home / ".codex").mkdir(exist_ok=True)
    (c.home / ".codex/auth.json").write_text('{"secret":"do not copy"}')
    sessions, errors = discover(c)
    assert not errors
    assert len(sessions) == 1
    bundle = capture(c, sessions[0])
    manifest = verify_bundle(bundle)
    data = [bundle / x["stored"] for x in manifest["files"]]
    assert data[0].read_bytes().endswith(b'"last saved turn"}\n')
    assert all("auth.json" not in x["source"] for x in manifest["files"])


def test_failed_revision_keeps_last_verified_copy(tmp_path):
    c = fixture_config(tmp_path)
    p = write_session(c)
    sessions, _ = discover(c)
    bundle = capture(c, sessions[0])
    before = verify_bundle(bundle)
    p.write_text("not json\n")
    with pytest.raises(ValueError):
        capture(c, sessions[0])
    assert verify_bundle(bundle) == before
    p.unlink()
    assert verify_bundle(bundle) == before


def test_codex_database_exports_only_session_rows(tmp_path):
    c = fixture_config(tmp_path)
    write_session(c)
    db = c.home / ".codex/state_5.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, title TEXT)")
    con.execute("CREATE TABLE remote_control_enrollments (secret TEXT)")
    con.execute(
        "INSERT INTO threads VALUES (?, ?)", ("00000000-0000-4000-8000-000000000001", "wanted")
    )
    con.execute("INSERT INTO threads VALUES ('other','not wanted')")
    con.execute("INSERT INTO remote_control_enrollments VALUES ('excluded')")
    con.commit()
    sessions, _ = discover(c)
    bundle = capture(c, sessions[0])
    m = verify_bundle(bundle)
    meta = json.loads((bundle / m["metadata"]).read_text())
    assert meta["state_5.sqlite"]["threads"]["rows"] == [
        {"id": "00000000-0000-4000-8000-000000000001", "title": "wanted"}
    ]
    assert "remote_control_enrollments" not in meta["state_5.sqlite"]


def test_verify_rejects_traversal_and_modified_content(tmp_path):
    c = fixture_config(tmp_path)
    write_session(c)
    sessions, _ = discover(c)
    bundle = capture(c, sessions[0])
    m = verify_bundle(bundle)
    target = bundle / m["files"][0]["stored"]
    target.write_text("changed")
    with pytest.raises(ValueError):
        verify_bundle(bundle)


def test_claude_subagents_and_file_history_are_in_bundle(tmp_path):
    c = fixture_config(tmp_path)
    p = write_session(c, "claude")
    sub = p.with_suffix("") / "subagents/child.jsonl"
    sub.parent.mkdir(parents=True)
    sub.write_text('{"type":"message","text":"child"}\n')
    history = c.home / ".claude/file-history" / p.stem / "version"
    history.parent.mkdir(parents=True)
    history.write_text("original file")
    sessions, _ = discover(c)
    m = verify_bundle(capture(c, sessions[0]))
    assert len([f for f in m["files"] if f["source"] != "@metadata"]) == 3


def test_failed_native_copy_does_not_leave_partial_bundle(tmp_path, monkeypatch):
    from importlib import import_module

    module = import_module("session_recovery.capture")
    c = fixture_config(tmp_path)
    write_session(c)
    session = discover(c)[0][0]

    def fail(source, target, limit):
        target.write_bytes(b"partial")
        raise OSError("disk full")

    monkeypatch.setattr(module, "copy_source", fail)
    with pytest.raises(OSError):
        capture(c, session)
    assert not list((c.state_dir / "bundles").glob("*/*/files"))


def test_session_reuses_only_unchanged_verified_files(tmp_path):
    c = fixture_config(tmp_path)
    p = write_session(c, "claude")
    child = p.with_suffix("") / "subagents/child.jsonl"
    child.parent.mkdir(parents=True)
    child.write_text('{"text":"first"}\n')
    session = discover(c)[0][0]

    def child_copy(bundle):
        return bundle / next(
            f["stored"] for f in verify_bundle(bundle)["files"] if f["source"] == str(child)
        )

    original = child_copy(capture(c, session))
    with p.open("a") as stream:
        stream.write('{"text":"more"}\n')
    second = child_copy(capture(c, session))
    assert second.samefile(original)
    assert not second.samefile(child)
    child.write_text('{"text":"other"}\n')
    third = child_copy(capture(c, session))
    assert not third.samefile(original)
    assert third.read_bytes() == child.read_bytes()
    child.unlink()
    assert child_copy(capture(c, session)).samefile(third)
    assert original.read_text() == '{"text":"first"}\n'
