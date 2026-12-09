import json
import sys

import pytest
from test_capture import fixture_config

from session_recovery.cli import main
from session_recovery.restic import Restic


def test_rex_layout_backup_and_explicit_apply(tmp_path, monkeypatch, capsys):
    config = fixture_config(tmp_path)
    monkeypatch.setenv("RESTIC_PASSWORD", "test-password")
    fake = tmp_path / "rex.py"
    calls = tmp_path / "calls.jsonl"
    fake.write_text(
        """
import json
import sys

log, *args = sys.argv[1:]
assert args.pop(0) == "--autostart=false"
if args[0] == "--server":
    assert args[1] == "/tmp/test-rex.sock"
    args = args[2:]
with open(log, "a") as stream:
    stream.write(json.dumps(args) + chr(10))
if args == ["ls", "--json"]:
    print('{"sessions":[{"session_id":"session:example","label":"Source"}]}')
elif args == ["api", "call", "session.view", "-"]:
    assert json.load(sys.stdin) == {"session_id": "session:example"}
    block = {"block_id": "block:1", "label": "Shell", "flavor": "com.superlogical.terminal.shell"}
    print(json.dumps({"session_id": "session:example", "label": "Source", "windows": [
        {"label": "Split", "layers": [
            {"kind": "tiled", "blocks": [block, {"block_id": "block:2", "label": "Tool"}],
             "layout": {"split": {"direction": "vertical", "ratio": 0.4,
                                  "before": {"block_id": "block:1"},
                                  "after": {"block_id": "block:2"}}}},
            {"kind": "floating", "blocks": [{"block_id": "block:3", "label": "Floating"}]}
        ]}
    ]}))
elif args == ["block", "call", "-b", "block:1", "process"]:
    print(json.dumps({"foreground": {"cwd": "/source/project", "argv": ["secret-command"]}}))
elif args == ["api", "call", "session.create", "-"]:
    print(json.dumps({"created": json.load(sys.stdin)}))
else:
    raise AssertionError(args)
"""
    )
    config.tasks_command = [sys.executable, "-c", "print('[]')"]
    config.rex_command = [sys.executable, str(fake), str(calls)]
    config_file = tmp_path / "settings.json"
    config_file.write_text(config.model_dump_json())
    Restic(config).run(["init", "--json"])

    def cli(*args, expected=0):
        monkeypatch.setattr(sys, "argv", ["session-recovery", "--config", str(config_file), *args])
        assert main() == expected
        captured = capsys.readouterr()
        return json.loads(captured.out) if not expected else captured.err

    assert cli("backup")["coverage_complete"]
    staged = tmp_path / "staged"
    assert cli("restore", str(staged))["verified_rex_sessions"] == 1
    assert (staged / "herdr.json").exists()
    layout_file = staged / "rex.json"
    document = json.loads(layout_file.read_text())
    assert "secret-command" not in layout_file.read_text()
    assert "Floating" not in layout_file.read_text()
    assert len(calls.read_text().splitlines()) == 3

    args = ("rex-layout", str(staged), "--session", "session:example")
    assert cli(*args)["label"] == "Source"
    assert len(calls.read_text().splitlines()) == 3
    assert "explicit target" in cli(*args, "--apply", expected=1)

    split = document["sessions"][0]["windows"][0]["layout"]["split"]
    split["before"]["pane"]["command"] = ["unsafe"]
    layout_file.write_text(json.dumps(document))
    assert "Extra inputs" in cli(*args, "--apply", "--server", "/tmp/test-rex.sock", expected=1)
    assert len(calls.read_text().splitlines()) == 3
    del split["before"]["pane"]["command"]
    layout_file.write_text(json.dumps(document))

    created = cli(*args, "--apply", "--server", "/tmp/test-rex.sock")["created"]
    assert created["label"] == "Source"
    windows = created["initial_windows"]
    assert [window["window_label"] for window in windows] == ["Split"]
    restored = windows[0]["layout"]["split"]
    assert (restored["direction"], restored["ratio"]) == ("vertical", 0.4)
    assert restored["before"]["block"] == {
        "flavor": "com.superlogical.terminal.shell",
        "label": "Shell",
        "options": {"cwd": "/source/project"},
    }
    assert restored["after"]["block"] == {
        "flavor": "com.superlogical.terminal.shell",
        "label": "Tool",
    }


@pytest.mark.parametrize("document", [{"version": 2, "sessions": []}, {"version": 1}])
def test_rex_snapshot_validation_rejects_unknown_or_incomplete_format(tmp_path, document):
    from session_recovery.restore import verify_snapshot

    (tmp_path / "registry.json").write_text("{}")
    (tmp_path / "rex.json").write_text(json.dumps(document))
    with pytest.raises(ValueError):
        verify_snapshot(tmp_path)
