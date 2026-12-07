"""Persistent protection is independent of source-file and task deletion."""

import json
import os
import tempfile
from pathlib import Path

DAY = 86400
TERMINAL = {"Completed", "Canceled"}


def atomic_json(path: Path, value, *, durable=False):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as out:
            json.dump(value, out, indent=2)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
        if durable:
            # Persist both the rename and its state subdirectory when newly created.
            for directory in (path.parent, path.parent.parent):
                directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class Registry:
    def __init__(self, path: Path):
        self.path = path
        self.sessions = json.loads(path.read_text()) if path.exists() else {}

    def observe(self, key, activity):
        entry = self.sessions.setdefault(key, {"activity": activity, "tasks": {}, "pinned": False})
        if activity > entry["activity"]:
            for task in entry["tasks"].values():
                if task.get("released_at") is None or activity > task["released_at"]:
                    task["released_at"] = None
            if entry.get("finished_at") is not None:
                entry.setdefault("recovery_finished_at", entry["finished_at"])
            if entry.get("finished_at") is None or activity > entry["finished_at"]:
                entry["finished_at"] = None
            entry["activity"] = activity
        return entry

    def link(self, key, task_id, status):
        task = self.sessions[key]["tasks"].setdefault(task_id, {"released_at": None})
        if status not in TERMINAL and task.get("status") in TERMINAL:
            task["released_at"] = None
        task["status"] = status

    def finish(self, key, now):
        self.sessions[key]["finished_at"] = now
        self.sessions[key]["recovery_finished_at"] = now

    def release(self, key, task_id, now):
        self.sessions[key]["tasks"][task_id]["released_at"] = now

    def pin(self, key, pinned):
        self.sessions[key]["pinned"] = pinned

    def save(self):
        atomic_json(self.path, self.sessions)


def eligible(session, now, recent_days=30, release_days=90):
    if session.get("pinned") or session.get("live"):
        return False
    if now - session["activity"] < recent_days * DAY:
        return False
    for task in session["tasks"].values():
        released = task.get("released_at")
        if task.get("status") not in TERMINAL or released is None:
            return False
        if now - released < release_days * DAY:
            return False
    return True


def protected_keys(sessions, now, recent_days=30, release_days=90):
    selected = {
        key
        for key, value in sessions.items()
        if not eligible(value, now, recent_days, release_days)
    }
    pending = list(selected)
    while pending:
        for child in sessions[pending.pop()].get("dependencies", []):
            if child in sessions and child not in selected:
                selected.add(child)
                pending.append(child)
    return selected
