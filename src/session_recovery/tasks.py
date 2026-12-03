"""Task links are untrusted text, never executable resume scripts."""

import json
import re
import shlex
import subprocess
import uuid

import httpx

UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


def parse_resume(text):
    result = []
    for line in text.splitlines():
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
        if not match:
            raise ValueError("Resume identity is not an exact native UUID")
        if args[3:] and not (len(args) == 5 and args[3] in {"-C", "--cd"}):
            raise ValueError("Unsupported resume arguments")
        result.append((agent, str(uuid.UUID(match.group()))))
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
    rows, after = [], None
    with httpx.Client(timeout=60) as client:
        while True:
            request = {
                "table": "tasks",
                "columns": ["id", "status", "agent_sessions", "deleted_at"],
                "limit": 200,
            }
            if after:
                request["after"] = after
            response = client.post(
                config.tasks_url.rstrip("/") + "/v1/rows/pull",
                headers={"Authorization": f"Bearer {token}"},
                json=request,
            )
            response.raise_for_status()
            data = response.json()
            batch = data["rows"]
            if not isinstance(batch, list):
                raise TypeError("Incomplete task page")
            rows.extend(batch)
            cursor = data.get("next_cursor")
            if cursor is None:
                break
            if not isinstance(cursor, str) or not batch or (after and cursor <= after):
                raise ValueError("Nonadvancing task cursor")
            after = cursor
    return rows


def reconcile(registry, tasks):
    missing, errors = [], []
    for task in tasks:
        if task.get("deleted_at") or not task.get("agent_sessions"):
            continue
        try:
            refs = parse_resume(task["agent_sessions"])
        except ValueError as exc:
            errors.append(f"Task {task['id']}: {exc}")
            continue
        for agent, sid in refs:
            keys = [k for k in registry.sessions if k.split("/")[1:] == [agent, sid]]
            if not keys:
                missing.append({"task_id": task["id"], "agent": agent, "native_id": sid})
            for key in keys:
                registry.link(key, task["id"], task.get("status", "Unknown"))
    return {"missing": missing, "errors": errors}
