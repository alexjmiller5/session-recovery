import subprocess

import pytest
from test_capture import fixture_config, write_session

from session_recovery.capture import capture, discover
from session_recovery.restore import import_bundle
from session_recovery.workspace import capture_workspace


def test_native_import_refuses_to_overwrite_destination(tmp_path):
    c = fixture_config(tmp_path)
    source = write_session(c)
    sessions, _ = discover(c)
    bundle = capture(c, sessions[0])
    destination = tmp_path / "destination"
    import_bundle(bundle, destination)
    target = destination / source.relative_to(c.home)
    assert target.read_bytes() == source.read_bytes()
    target.write_text("newer destination")
    with pytest.raises(ValueError, match="conflict"):
        import_bundle(bundle, destination)
    assert target.read_text() == "newer destination"


def test_import_rejects_destination_symlink(tmp_path):
    c = fixture_config(tmp_path)
    write_session(c)
    sessions, _ = discover(c)
    bundle = capture(c, sessions[0])
    destination = tmp_path / "destination"
    destination.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (destination / ".codex").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        import_bundle(bundle, destination)
    assert not list(outside.iterdir())


def test_unfinished_workspace_and_credentials_exclusion(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", str(root)], check=True, capture_output=True)
    (root / "file.txt").write_text("original")
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Example",
            "-c",
            "user.email=example@example.test",
            "-c",
            "core.hooksPath=/dev/null",
            "commit",
            "-m",
            "fixture",
        ],
        check=True,
        capture_output=True,
    )
    (root / "file.txt").write_text("unfinished change")
    (root / "new.txt").write_text("untracked work")
    (root / ".env").write_text("credential=excluded")
    destination = tmp_path / "workspace"
    result = capture_workspace(root, destination, 1024)
    assert (destination / "files/file.txt").read_text() == "unfinished change"
    assert (destination / "files/new.txt").read_text() == "untracked work"
    assert not (destination / "files/.env").exists()
    assert ".env" in result["excluded"]


def test_schema_mismatch_is_rejected_before_any_file_is_imported(tmp_path):
    import sqlite3

    c = fixture_config(tmp_path)
    source = write_session(c)
    db = sqlite3.connect(c.home / ".codex/state_5.sqlite")
    db.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, title TEXT)")
    db.execute("INSERT INTO threads VALUES (?, ?, ?)", (source.stem, str(source), "saved"))
    db.commit()
    db.close()
    bundle = capture(c, discover(c)[0][0])
    home = tmp_path / "destination"
    (home / ".codex").mkdir(parents=True)
    db = sqlite3.connect(home / ".codex/state_5.sqlite")
    db.execute(
        "CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, title TEXT, extra TEXT)"
    )
    db.commit()
    db.close()
    with pytest.raises(ValueError):
        import_bundle(bundle, home)
    assert not (home / source.relative_to(c.home)).exists()


def test_machine_local_integer_ids_do_not_drop_restored_metadata(tmp_path):
    import sqlite3

    c = fixture_config(tmp_path)
    source = write_session(c)
    sql = "CREATE TABLE session_model_ids (id INTEGER PRIMARY KEY, session_id TEXT, kind TEXT)"
    db = sqlite3.connect(c.home / ".codex/state_5.sqlite")
    db.execute(sql)
    db.execute("INSERT INTO session_model_ids VALUES (1, ?, ?)", (source.stem, "saved"))
    db.commit()
    db.close()
    bundle = capture(c, discover(c)[0][0])
    home = tmp_path / "destination"
    (home / ".codex").mkdir(parents=True)
    db = sqlite3.connect(home / ".codex/state_5.sqlite")
    db.execute(sql)
    db.execute("INSERT INTO session_model_ids VALUES (1, 'other', 'existing')")
    db.commit()
    db.close()
    import_bundle(bundle, home)
    db = sqlite3.connect(home / ".codex/state_5.sqlite")
    assert db.execute("SELECT count(*) FROM session_model_ids").fetchone()[0] == 2
    db.close()


def test_read_only_repository_mode_never_attempts_mutation(tmp_path):
    from session_recovery.restic import Restic

    c = fixture_config(tmp_path)
    c.read_only = True
    with pytest.raises(ValueError, match="Read-only"):
        Restic(c).run(["backup", "."])
