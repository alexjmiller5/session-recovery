import json
import os
import subprocess

from .tasks import command_value


class Restic:
    def __init__(self, config):
        self.config = config

    def run(self, args, cwd=None, *, retry_lock=None):
        operation = args[0]
        if self.config.read_only:
            if operation not in {"restore", "snapshots", "ls", "cat", "dump"}:
                raise ValueError("Read-only repository mode refuses mutations")
            args = ["--no-lock", *args]
        if retry_lock is not None:
            args = ["--retry-lock", retry_lock, *args]
        env = dict(os.environ)
        for name, argv in self.config.environment_commands.items():
            if not name.replace("_", "").isalnum() or not name.isupper():
                raise ValueError("Invalid credential environment name")
            if name not in env:
                env[name] = command_value(argv)
        env["RESTIC_REPOSITORY"] = self.config.repository
        env["RESTIC_CACHE_DIR"] = str(self.config.state_dir / "restic-cache")
        if operation in {"backup", "check", "forget"}:
            # A killed job leaves its lock behind and blocks every later one; unlock drops stale locks only.
            subprocess.run(
                [self.config.restic, "unlock"],
                env=env,
                capture_output=True,
                timeout=600,
                check=False,
            )
        p = subprocess.run(
            [self.config.restic, *args],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=4 * 3600 if operation == "check" else 3600,
            check=False,
        )
        if p.returncode:
            # Child stderr can contain provider data; never include credentials in logs.
            raise ValueError(f"Restic {operation} failed with exit {p.returncode}")
        return p.stdout

    def snapshots(self):
        return json.loads(self.run(["snapshots", "--json"])) or []
