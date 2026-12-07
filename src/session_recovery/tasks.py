"""Task links are untrusted text, never executable resume scripts."""

import json
import re
import shlex
import subprocess
import uuid
from datetime import datetime

import httpx

from .registry import atomic_json
from .table_pull import pull_table

UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


def parse_resume(text):
    result = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(("https://", "http://")):
            continue
        line = re.sub(r"^[^;&$`]*:\s*(?=(?:cd|codex|claude|pi)\s)", "", line)
        line = re.sub(r"\s+\([^()\n]*\)\s*$", "", line)
        if not line.strip():
            continue
        if any(token in line for token in ("$", "`", ";", "|", "\x00", "\r")):
            raise ValueError("Unsafe or unsupported resume syntax")
        args = shlex.split(line)
        if args[:1] == ["cd"] and len(args) > 3 and args[2] == "&&":
            args = args[3:]
        if len(args) < 3 or any(x in args for x in ("&&", "&", ">", "<")):
            raise ValueError("Unsupported resume syntax")
        agent, flag, target = args[:3]
        if (agent, flag) not in {("codex", "resume"), ("claude", "--resume"), ("pi", "--session")}:
            raise ValueError("Unsupported resume command")
        match = UUID.search(target) if agent == "pi" else UUID.fullmatch(target)
        legacy = agent == "claude" and re.fullmatch(r"[A-Za-z0-9]{20,64}", target)
        if not match and not legacy:
            raise ValueError("Resume identity is not an exact native UUID")
        if args[3:] and not (len(args) == 5 and args[3] in {"-C", "--cd"}):
            raise ValueError("Unsupported resume arguments")
        result.append((agent, str(uuid.UUID(match.group())) if match else target))
    return result


def command_value(argv):
    p = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False)
    if p.returncode or not p.stdout.strip():
        raise ValueError("Configured credential/data command failed")
    return p.stdout.strip()


def read_tasks(config):
    if config.tasks_command:
        rows = json.loads(command_value(config.tasks_command))
        if not isinstance(rows, list):
            raise ValueError("Task command must return a complete JSON array")
        return rows
    if not config.tasks_url:
        raise ValueError("A complete task source is required")
    token = command_value(config.tasks_token_command)
    cache_path = config.state_dir / "tasks-cache.json"
    cached = (
        json.loads(cache_path.read_text()) if cache_path.exists() else {"rows": {}, "state": {}}
    )
    with httpx.Client(timeout=60) as client:

        def post(route, body):
            response = client.post(
                config.tasks_url.rstrip("/") + route,
                headers={"Authorization": f"Bearer {token}"},
                json=body,
            )
            response.raise_for_status()
            return response.json()

        changes = pull_table(
            config.tasks_url,
            token,
            "tasks",
            ["id", "status", "agent_sessions"],
            cached["state"],
            post=post,
        )
    rows = {} if changes["full"] else cached["rows"]
    for row in changes["rows"]:
        rows[row["id"]] = row
    for deleted in changes["deleted"]:
        rows.pop(deleted, None)
    atomic_json(cache_path, {"rows": rows, "state": changes["state"]})
    return list(rows.values())


def reconcile(registry, tasks):
    missing, errors, external = [], [], []
    keys_by_identity = {}
    for key in registry.sessions:
        keys_by_identity.setdefault(tuple(key.split("/")[1:]), []).append(key)
    for task in tasks:
        if task.get("deleted_at") or not task.get("agent_sessions"):
            continue
        external.extend(
            {"task_id": task["id"], "url": line.strip()}
            for line in task["agent_sessions"].splitlines()
            if line.strip().startswith(("https://", "http://"))
        )
        try:
            refs = parse_resume(task["agent_sessions"])
        except ValueError as exc:
            errors.append(f"Task {task['id']}: {exc}")
            continue
        for agent, sid in refs:
            keys = keys_by_identity.get((agent, sid), ())
            if not keys:
                missing.append({"task_id": task["id"], "agent": agent, "native_id": sid})
            for key in keys:
                registry.link(key, task["id"], task.get("status", "Unknown"))
                protection = registry.sessions[key]["tasks"][task["id"]]
                released = protection.get("released_at")
                if (
                    released is not None
                    and task.get("hub_at")
                    and datetime.fromisoformat(task["hub_at"]).timestamp() > released
                ):
                    protection["released_at"] = None
    return {"missing": missing, "errors": errors, "external_refs": external}
