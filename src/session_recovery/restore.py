import json
import os
import shutil
import sqlite3
from pathlib import Path

from .capture import DATABASES, digest, verify_bundle
from .safety import credential_path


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


def import_bundle(bundle, home, mappings=None, transcript_only=False):
    manifest = verify_bundle(bundle)
    home, mappings = Path(home), mappings or {}
    actions = []
    for entry in manifest["files"]:
        if entry["source"] == "@metadata":
            continue
        if credential_path(Path(entry["source"]), Path(manifest["source_home"])):
            raise ValueError("Native credential import refused")
        target = destination_path(entry["source"], manifest["source_home"], home, mappings)
        if credential_path(target, home) or target.is_symlink():
            raise ValueError("Unsafe native destination")
        if target.exists():
            if digest(target) != entry["sha256"]:
                raise ValueError(f"Destination conflict: {target}")
        else:
            actions.append((bundle / entry["stored"], target, entry["sha256"]))
    metadata = json.loads((bundle / manifest["metadata"]).read_text())
    connections, created = [], []
    try:
        if not transcript_only:
            for name, tables in metadata.items():
                if name not in DATABASES:
                    raise ValueError("Unsupported native metadata database")
                if not any(data["rows"] for data in tables.values()):
                    continue
                path = home / ".codex" / name
                if not path.is_file() or path.is_symlink():
                    raise ValueError(
                        "Initialize the native client schema first, or explicitly use transcript-only import"
                    )
                con = sqlite3.connect(path, timeout=10)
                connections.append(con)
                con.execute("BEGIN IMMEDIATE")
                present = {
                    row[0]
                    for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
                }
                for table, data in tables.items():
                    if not data["rows"]:
                        continue
                    if table not in DATABASES[name] or table not in present:
                        raise ValueError("Native metadata schema unavailable")
                    info = list(con.execute(f'PRAGMA table_info("{table}")'))
                    columns = [r[1] for r in info]
                    if data["columns"] != columns:
                        raise ValueError("Native metadata schema mismatch")
                    integer_id = any(
                        r[1] == "id" and r[2].upper() == "INTEGER" and r[5] for r in info
                    )
                    if integer_id:
                        for other in present:
                            if any(
                                r[2] == table
                                for r in con.execute(f'PRAGMA foreign_key_list("{other}")')
                            ):
                                raise ValueError(
                                    "Native integer identity has dependent rows; import requires an adapter update"
                                )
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
                        used = [col for col in columns if not (integer_id and col == "id")]
                        values = [record[col] for col in used]
                        names = ",".join('"' + col + '"' for col in used)
                        where = " AND ".join('"' + col + '" IS ?' for col in used)
                        if con.execute(f'SELECT 1 FROM "{table}" WHERE {where}', values).fetchone():
                            continue
                        marks = ",".join("?" for _ in used)
                        try:
                            con.execute(f'INSERT INTO "{table}" ({names}) VALUES ({marks})', values)
                        except sqlite3.IntegrityError as exc:
                            raise ValueError("Destination native metadata conflict") from exc
        # All schemas and row conflicts have been checked inside uncommitted transactions.
        for source, target, checksum in actions:
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with target.open("xb") as out, source.open("rb") as incoming:
                shutil.copyfileobj(incoming, out)
            os.chmod(target, 0o600)
            created.append((target, checksum))
        for con in connections:
            con.commit()
    except (OSError, ValueError, sqlite3.Error):
        for con in connections:
            con.rollback()
        for target, checksum in created:
            if target.is_file() and not target.is_symlink() and digest(target) == checksum:
                target.unlink()
        raise
    finally:
        for con in connections:
            con.close()
    return {
        "native_id": manifest["native_id"],
        "agent": manifest["agent"],
        "copied": len(actions),
        "metadata_complete": not transcript_only,
        "warnings": ["Transcript-only import; native metadata was not imported"]
        if transcript_only
        else [],
    }


def verify_snapshot(root):
    from .rex_layout import SNAPSHOT as REX_SNAPSHOT
    from .rex_layout import read_rex_layout
    from .workspace import verify_workspace

    entries = json.loads((root / "registry.json").read_text())
    for key, entry in entries.items():
        bundle = root / entry["bundle"]
        if not bundle.resolve().is_relative_to(root.resolve()):
            raise ValueError("Unsafe snapshot bundle path")
        manifest = verify_bundle(bundle)
        if manifest["key"] != key:
            raise ValueError("Snapshot session identity mismatch")
    workspaces = list((root / "workspaces").glob("*"))
    for workspace in workspaces:
        verify_workspace(workspace)
    result = {"verified_sessions": len(entries), "verified_workspaces": len(workspaces)}
    if (root / REX_SNAPSHOT).exists():
        result["verified_rex_sessions"] = len(read_rex_layout(root).sessions)
    return result
