"""Native, immutable session bundles. A new revision never replaces an old one."""

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from .registry import atomic_json

DATABASES = {
    "state_5.sqlite": {
        "threads": "id",
        "thread_dynamic_tools": "thread_id",
        "thread_spawn_edges": "parent_thread_id",
        "thread_attachments": "thread_id",
        "guardian_review_feedback": "thread_id",
        "session_model_ids": "session_id",
    },
    "thread_history_1.sqlite": {
        "thread_turns": "thread_id",
        "thread_items": "thread_id",
        "thread_history_projection_state": "thread_id",
        "thread_realtime_items": "thread_id",
    },
    "goals_1.sqlite": {"thread_goals": "thread_id"},
    "memories_1.sqlite": {"stage1_outputs": "thread_id"},
}


@dataclass
class Session:
    agent: str
    native_id: str
    path: Path
    cwd: str
    activity: float

    def key(self, machine):
        return f"{machine}/{self.agent}/{self.native_id}"


def json_lines(path):
    process = None
    if path.suffix == ".zst":
        process = subprocess.Popen(["zstd", "-dc", str(path)], stdout=subprocess.PIPE)
        source = process.stdout
    else:
        source = path.open("rb")
    try:
        for line in source:
            if not line.endswith(b"\n"):
                break
            if line.strip():
                yield json.loads(line)
    finally:
        source.close()
        if process:
            process.terminate()
            process.wait()


def discover(config):
    sessions, errors = [], []
    roots = {
        "claude": [config.home / ".claude/projects"],
        "codex": [config.home / ".codex/sessions", config.home / ".codex/archived_sessions"],
        "pi": [config.home / ".pi/agent/sessions"],
    }
    for agent, paths in roots.items():
        for root in paths:
            if not root.exists():
                continue
            for path in sorted(root.rglob("*.jsonl*")):
                if path.is_symlink() or not path.is_file():
                    errors.append(f"Unsupported session path: {path}")
                    continue
                if agent == "claude" and "subagents" in path.parts:
                    continue
                try:
                    meta = {}
                    for n, row in enumerate(json_lines(path)):
                        if agent == "codex" and row.get("type") == "session_meta":
                            meta = row["payload"]
                            break
                        if agent == "pi" and row.get("type") == "session":
                            meta = row
                            break
                        if agent == "claude" and row.get("sessionId"):
                            meta = {"id": row["sessionId"], "cwd": row.get("cwd", "")}
                            break
                        if n > 200:
                            break
                    sid = str(uuid.UUID(meta["id"]))
                    sessions.append(
                        Session(agent, sid, path, meta.get("cwd", ""), path.stat().st_mtime)
                    )
                except (ValueError, KeyError, OSError) as exc:
                    errors.append(f"{path}: {exc}")
    return sessions, errors


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def safe_file(path, root):
    if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"Unsafe source: {path}")
    return path


def sqlite_metadata(config, sid):
    result = {}
    for db, tables in DATABASES.items():
        source = config.home / ".codex" / db
        if not source.exists():
            continue
        con = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=10)
        con.row_factory = sqlite3.Row
        try:
            con.execute("BEGIN")
            available = {
                x[0] for x in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            export = {}
            for table, column in tables.items():
                if table not in available:
                    continue
                columns = [r[1] for r in con.execute(f'PRAGMA table_info("{table}")')]
                if column not in columns:
                    raise ValueError(f"Unsupported schema: {db}.{table}")
                rows = [
                    dict(row)
                    for row in con.execute(f'SELECT * FROM "{table}" WHERE "{column}"=?', (sid,))
                ]
                export[table] = {"columns": columns, "rows": rows}
            result[db] = export
        finally:
            con.close()
    return result


def dependencies(config, session):
    sources = [session.path]
    if session.agent == "claude":
        for root in [
            session.path.with_suffix(""),
            config.home / ".claude/file-history" / session.native_id,
            session.path.parent / "memory",
        ]:
            if root.exists():
                # Memory can be a supported symlink; its resolved content is user data.
                resolved = root.resolve()
                sources.extend(p for p in resolved.rglob("*") if p.is_file() and not p.is_symlink())
    for row in json_lines(session.path):
        stack = [row]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                if item.get("type") in {"image", "input_image", "image_url", "document", "file"}:
                    value = item.get("image_url") or item.get("url") or item.get("path")
                    if isinstance(value, dict):
                        value = value.get("url")
                    if isinstance(value, str) and (value.startswith(("file://", "/"))):
                        p = Path(value.removeprefix("file://"))
                        roots = [config.home, *config.artifact_roots]
                        if not any(p.resolve().is_relative_to(r.resolve()) for r in roots):
                            raise ValueError(f"Attachment outside allowed roots: {p}")
                        if not p.is_file():
                            raise ValueError(f"Missing attachment: {p}")
                        sources.append(p)
                stack.extend(item.values())
            elif isinstance(item, list):
                stack.extend(item)
    return list(dict.fromkeys(sources))


def copy_source(source, target, max_bytes):
    stat = source.stat()
    if stat.st_size > max_bytes:
        raise ValueError(f"File exceeds configured capture limit: {source}")
    if source.suffix == ".jsonl":
        remaining = stat.st_size
        with source.open("rb") as incoming, target.open("wb") as out:
            for line in incoming:
                remaining -= len(line)
                if remaining < 0 or not line.endswith(b"\n"):
                    break
                if line.strip():
                    json.loads(line)
                out.write(line)
    else:
        shutil.copyfile(source, target)
        after = source.stat()
        if (after.st_size, after.st_mtime_ns) != (stat.st_size, stat.st_mtime_ns):
            raise ValueError(f"Source changed during capture: {source}")
    os.chmod(target, 0o600)


def capture(config, session):
    sources = dependencies(config, session)
    metadata = sqlite_metadata(config, session.native_id) if session.agent == "codex" else {}
    key = session.key(config.machine)
    identifier = hashlib.sha256(key.encode()).hexdigest()
    signature = hashlib.sha256(
        json.dumps(
            {
                "sources": [(str(p), p.stat().st_size, p.stat().st_mtime_ns) for p in sources],
                "metadata": metadata,
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()
    parent = config.state_dir / "bundles" / identifier
    pointer = parent / "latest.json"
    if pointer.exists():
        previous = json.loads(pointer.read_text())
        if previous["signature"] == signature:
            bundle = parent / previous["revision"]
            verify_bundle(bundle)
            return bundle
    revision = uuid.uuid4().hex
    bundle = parent / revision
    bundle.mkdir(parents=True, mode=0o700)
    (bundle / "files").mkdir(mode=0o700)
    files = []
    for n, source in enumerate(sources):
        if source.is_symlink():
            raise ValueError(f"Symlink capture refused: {source}")
        stored = f"files/{n:06d}"
        copy_source(source, bundle / stored, config.max_file_bytes)
        files.append(
            {
                "source": str(source),
                "stored": stored,
                "size": (bundle / stored).stat().st_size,
                "sha256": digest(bundle / stored),
            }
        )
    atomic_json(bundle / "metadata.json", metadata)
    files.append(
        {
            "source": "@metadata",
            "stored": "metadata.json",
            "size": (bundle / "metadata.json").stat().st_size,
            "sha256": digest(bundle / "metadata.json"),
        }
    )
    manifest = {
        "format": 1,
        "key": key,
        "agent": session.agent,
        "native_id": session.native_id,
        "source_home": str(config.home),
        "source_path": str(session.path),
        "cwd": session.cwd,
        "activity": session.activity,
        "captured_at": time.time(),
        "metadata": "metadata.json",
        "files": files,
        "signature": signature,
    }
    atomic_json(bundle / "manifest.json", manifest)
    verify_bundle(bundle)
    atomic_json(pointer, {"revision": revision, "signature": signature})
    return bundle


def verify_bundle(bundle):
    if bundle.is_symlink():
        raise ValueError("Bundle cannot be a symlink")
    manifest = json.loads((bundle / "manifest.json").read_text())
    if manifest.get("format") != 1 or not manifest.get("files"):
        raise ValueError("Unsupported or empty bundle")
    for entry in manifest["files"]:
        path = bundle / entry["stored"]
        safe_file(path, bundle)
        if path.stat().st_size != entry["size"] or digest(path) != entry["sha256"]:
            raise ValueError(f"Bundle content mismatch: {entry['stored']}")
    return manifest
