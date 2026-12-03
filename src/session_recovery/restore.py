import json
import os
import shutil
import sqlite3
from pathlib import Path

from .capture import DATABASES, digest, verify_bundle


def destination_path(source, source_home, home, mappings):
    source = Path(source)
    candidates = [(Path(a), Path(b)) for a, b in mappings.items()]
    candidates.append((Path(source_home), home))
    for old, new in sorted(candidates, key=lambda item: len(str(item[0])), reverse=True):
        if source.is_relative_to(old):
            target = new / source.relative_to(old)
            if not target.resolve().is_relative_to(new.resolve()):
                raise ValueError("Destination symlink escapes mapped root")
            return target
    raise ValueError(f"No destination mapping for source: {source}")


def import_bundle(bundle, home, mappings=None):
    manifest = verify_bundle(bundle)
    home = Path(home)
    mappings = mappings or {}
    actions = []
    for entry in manifest["files"]:
        if entry["source"] == "@metadata":
            continue
        target = destination_path(entry["source"], manifest["source_home"], home, mappings)
        if target.is_symlink():
            raise ValueError("Destination symlink refused")
        if target.exists():
            if digest(target) != entry["sha256"]:
                raise ValueError(f"Destination conflict: {target}")
        else:
            actions.append((bundle / entry["stored"], target))
    metadata = json.loads((bundle / manifest["metadata"]).read_text())
    # Refuse an existing native thread before touching files or any database.
    for name, tables in metadata.items():
        if name not in DATABASES:
            raise ValueError("Unsupported native metadata database")
        path = home / ".codex" / name
        if path.exists():
            con = sqlite3.connect(path)
            try:
                if "threads" in tables:
                    existing = con.execute(
                        "SELECT rollout_path FROM threads WHERE id=?", (manifest["native_id"],)
                    ).fetchone()
                    if existing and actions:
                        raise ValueError("Native session conflict")
            finally:
                con.close()
    for source, target in actions:
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Exclusive creation also closes the race between preflight and copying.
        with target.open("xb") as out, source.open("rb") as incoming:
            shutil.copyfileobj(incoming, out)
        os.chmod(target, 0o600)
    for name, tables in metadata.items():
        path = home / ".codex" / name
        if not path.exists():
            # The installed native app owns schema creation. Rollouts remain portable.
            continue
        con = sqlite3.connect(path, timeout=10)
        try:
            with con:
                present = {
                    row[0]
                    for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
                }
                for table, data in tables.items():
                    if table not in DATABASES[name] or table not in present:
                        continue
                    columns = [r[1] for r in con.execute(f'PRAGMA table_info("{table}")')]
                    if data["columns"] != columns:
                        raise ValueError("Native metadata schema mismatch; rollouts preserved")
                    names = ",".join('"' + col + '"' for col in columns)
                    marks = ",".join("?" for _ in columns)
                    for record in data["rows"]:
                        record = dict(record)
                        if table == "threads":
                            for col in ("rollout_path", "cwd"):
                                if record.get(col):
                                    record[col] = str(
                                        destination_path(
                                            record[col], manifest["source_home"], home, mappings
                                        )
                                    )
                            for col in ("project_id", "thread_section_id"):
                                if col in record:
                                    record[col] = None
                        con.execute(
                            f'INSERT OR IGNORE INTO "{table}" ({names}) VALUES ({marks})',
                            [record[col] for col in columns],
                        )
        finally:
            con.close()
    return {"native_id": manifest["native_id"], "agent": manifest["agent"], "copied": len(actions)}
