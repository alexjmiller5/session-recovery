import os
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


def config_path():
    return (
        Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
        / "session-recovery/config.json"
    )


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")
    machine: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    state_dir: Path = Field(
        default_factory=lambda: (
            Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
            / "session-recovery"
        )
    )
    home: Path = Field(default_factory=Path.home)
    repository: str
    environment_commands: dict[str, list[str]] = {}
    tasks_command: list[str] = []
    tasks_url: str | None = None
    tasks_token_command: list[str] = []
    herdr_command: list[str] = ["hc", "connect"]
    rex_command: list[str] = []
    workspace_roots: list[Path] = []
    workspace_search_roots: list[Path] = []
    artifact_roots: list[Path] = []
    max_file_bytes: int = Field(default=128 * 1024 * 1024, gt=0)
    recent_days: int = Field(default=30, ge=1)
    release_days: int = Field(default=90, ge=90)
    restic: str = "restic"
    read_only: bool = False
    heartbeat_command: list[str] = []
    failure_command: list[str] = []
    coverage_heartbeat_command: list[str] = []
    coverage_failure_command: list[str] = []
    coverage_failure_threshold: int = Field(default=1, ge=1)
    integrity_backend_options: dict[str, str] = Field(default_factory=dict)
    integrity_heartbeat_command: list[str] = []
    integrity_failure_command: list[str] = []
    drill_heartbeat_command: list[str] = []
    drill_failure_command: list[str] = []
    maintenance_heartbeat_command: list[str] = []
    maintenance_failure_command: list[str] = []
    pruning_enabled: bool = False
    restic_cache_max_bytes: int = Field(default=2 * 1024**3, ge=0)

    @classmethod
    def load(cls, path=None):
        return cls.model_validate_json((path or config_path()).read_text())
