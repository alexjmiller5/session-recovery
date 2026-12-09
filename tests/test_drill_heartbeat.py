import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from session_recovery import maintenance


def test_only_scheduled_verified_restore_sends_heartbeat(tmp_path, monkeypatch):
    sent = []

    class Restic:
        def __init__(self, config):
            pass

        def run(self, args):
            (Path(args[-1]) / "registry.json").write_text("{}")

    def ping(command, **options):
        assert json.loads((tmp_path / "verification.json").read_text())["restored_at"] > 0
        sent.append(command)
        raise OSError("monitor unavailable")

    config = SimpleNamespace(state_dir=tmp_path, drill_heartbeat_command=["monitor"])
    monkeypatch.setattr(maintenance, "Restic", Restic)
    monkeypatch.setattr("subprocess.run", ping)

    assert maintenance.drill(config)["archive_restore"] == "passed"
    assert sent == []
    assert maintenance.drill(config, scheduled=True)["archive_restore"] == "passed"
    assert sent == [["monitor"]]


def test_failed_restore_does_not_send_heartbeat(tmp_path, monkeypatch):
    class Restic:
        def __init__(self, config):
            pass

        def run(self, args):
            raise ValueError("restore failed")

    def ping(*args, **kwargs):
        pytest.fail("a failed restore sent a success heartbeat")

    config = SimpleNamespace(state_dir=tmp_path, drill_heartbeat_command=["monitor"])
    monkeypatch.setattr(maintenance, "Restic", Restic)
    monkeypatch.setattr("subprocess.run", ping)
    with pytest.raises(ValueError, match="restore failed"):
        maintenance.drill(config, scheduled=True)
