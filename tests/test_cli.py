import json
import subprocess
import sys


def invoke(*args, input=None):
    return subprocess.run(
        [sys.executable, "-m", "session_recovery.cli", *args],
        check=False,
        input=input,
        capture_output=True,
        text=True,
    )


def test_config_and_lifecycle_are_operable_outside_repository(tmp_path):
    config = tmp_path / "config.json"
    state = tmp_path / "state"
    result = invoke(
        "--config",
        str(config),
        "config",
        "--stdin",
        input=json.dumps(
            {
                "machine": "example",
                "repository": str(tmp_path / "repository"),
                "state_dir": str(state),
            }
        ),
    )
    assert result.returncode == 0, result.stderr
    assert config.stat().st_mode & 0o777 == 0o600
    status = invoke("--config", str(config), "status")
    assert status.returncode == 0
    assert json.loads(status.stdout)["last_success"] is None


def test_release_requires_explicit_confirmation(tmp_path):
    config = tmp_path / "config.json"
    invoke(
        "--config",
        str(config),
        "config",
        "--stdin",
        input=json.dumps(
            {"machine": "example", "repository": "repository", "state_dir": str(tmp_path / "state")}
        ),
    )
    result = invoke("--config", str(config), "release", "example/codex/id", "--task", "task")
    assert result.returncode != 0
