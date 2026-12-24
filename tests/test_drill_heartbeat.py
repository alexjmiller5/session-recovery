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


def test_integrity_uses_bounded_lock_wait_and_reports_only_verified_success(tmp_path, monkeypatch):
    calls = []

    class Restic:
        def __init__(self, config):
            pass

        def run(self, args, *, retry_lock):
            calls.append((args, retry_lock))

    def ping(command, **options):
        assert json.loads((tmp_path / "verification.json").read_text())["checked_at"] > 0
        calls.append(command)

    config = SimpleNamespace(
        state_dir=tmp_path, integrity_heartbeat_command=["integrity"], integrity_backend_options={}
    )
    monkeypatch.setattr(maintenance, "Restic", Restic)
    monkeypatch.setattr("subprocess.run", ping)

    maintenance.check(config)
    assert calls == [(["check", "--read-data-subset=5%", "--with-cache"], "15m")]
    maintenance.check(config, scheduled=True)
    assert calls[-2:] == [
        (["check", "--read-data-subset=5%", "--with-cache"], "15m"),
        ["integrity"],
    ]

    config.integrity_backend_options = {"s3.connections": "24"}
    maintenance.check(config, scheduled=True)
    assert calls[-2:] == [
        (
            ["check", "--read-data-subset=5%", "--with-cache", "--option", "s3.connections=24"],
            "15m",
        ),
        ["integrity"],
    ]


@pytest.mark.parametrize(("operation", "hours"), [("check", 4), ("backup", 1)])
def test_only_integrity_has_a_longer_timeout(tmp_path, monkeypatch, operation, hours):
    def run(command, **options):
        if command[1] == "unlock":
            return SimpleNamespace(returncode=0, stdout="")
        assert options["timeout"] == hours * 3600
        return SimpleNamespace(returncode=0, stdout="")

    config = SimpleNamespace(
        read_only=False,
        environment_commands={},
        state_dir=tmp_path,
        repository="repo",
        restic="restic",
    )
    monkeypatch.setattr("subprocess.run", run)
    maintenance.Restic(config).run([operation])
