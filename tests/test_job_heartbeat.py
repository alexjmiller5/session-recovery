import json
import sys

import pytest

from session_recovery import cli
from session_recovery.heartbeat import send_heartbeat


def run(tmp_path, monkeypatch, *args, **settings):
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps(
            {
                "machine": "example",
                "repository": str(tmp_path / "repository"),
                "state_dir": str(tmp_path / "state"),
                "restic": "/usr/bin/false",
                **settings,
            }
        )
    )
    monkeypatch.setattr(sys, "argv", ["session-recovery", "--config", str(config), *args])
    return cli.main()


@pytest.mark.parametrize(
    ("setting", "args", "silent"),
    [
        ("failure_command", ["backup"], ["status"]),
        ("integrity_failure_command", ["check", "--scheduled"], ["check"]),
        ("drill_failure_command", ["drill", "--scheduled"], ["drill"]),
        ("maintenance_failure_command", ["maintenance", "--apply"], ["maintenance"]),
    ],
)
def test_terminal_job_failure_runs_only_its_failure_command(
    tmp_path, monkeypatch, setting, args, silent
):
    marker = tmp_path / "failed"
    settings = {setting: ["/usr/bin/touch", str(marker)], "pruning_enabled": True}

    run(tmp_path, monkeypatch, *silent, **settings)
    assert not marker.exists()
    assert run(tmp_path, monkeypatch, "--read-only", *args, **settings) == 1
    assert not marker.exists()
    assert run(tmp_path, monkeypatch, *args, **settings) == 1
    assert marker.exists()


def test_backup_skipped_for_a_busy_collector_is_not_a_failure(tmp_path, monkeypatch):
    marker = tmp_path / "failed"

    def busy(config, baseline):
        raise BlockingIOError("collector busy")

    monkeypatch.setattr(cli, "backup", busy)
    assert run(tmp_path, monkeypatch, "backup", failure_command=["/usr/bin/touch", str(marker)])
    assert not marker.exists()


def test_disabled_pruning_is_not_a_maintenance_failure(tmp_path, monkeypatch):
    marker = tmp_path / "failed"
    command = ["/usr/bin/touch", str(marker)]
    assert run(tmp_path, monkeypatch, "maintenance", "--apply", maintenance_failure_command=command)
    assert not marker.exists()


def test_applied_maintenance_sends_its_heartbeat_and_dry_run_does_not(tmp_path, monkeypatch):
    marker = tmp_path / "maintained"
    settings = {"maintenance_heartbeat_command": ["/usr/bin/touch", str(marker)]}
    monkeypatch.setattr(cli, "maintenance", lambda config, apply: {"pruned": apply})

    assert run(tmp_path, monkeypatch, "maintenance", **settings) == 0
    assert not marker.exists()
    assert run(tmp_path, monkeypatch, "maintenance", "--apply", **settings) == 0
    assert marker.exists()


def test_heartbeat_delivery_is_bounded_and_never_raises():
    send_heartbeat(["/bin/sleep", "5"], "Slow", timeout=0.1)
    send_heartbeat(["/usr/bin/false"], "Failing")
    send_heartbeat(["/nonexistent/monitor"], "Missing")
