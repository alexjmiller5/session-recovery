"""Capture unfinished working files without dependency trees or auth stores."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .registry import atomic_json
from .safety import credential_path

GIT_TIMEOUT = 10

EXCLUDED_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".build",
    "DerivedData",
    "CompilationCache.noindex",
    ".wrangler",
    "Pods",
    ".svelte-kit",
    ".next",
}
EXCLUDED_FILES = {
    "auth.json",
    ".credentials.json",
    "credentials.json",
    "keychain.db",
    "id_rsa",
    "id_ed25519",
}


def evicted(path):
    # A cloud file provider kept only a placeholder; reading it can fail instead of downloading.
    try:
        return bool(getattr(path.lstat(), "st_flags", 0) & 0x40000000)  # SF_DATALESS
    except OSError:
        return False


def excluded(path):
    return (
        bool(set(path.parts) & EXCLUDED_DIRS)
        or path.name in EXCLUDED_FILES
        or (path.name.startswith(".env") and path.name not in {".env.tpl", ".env.example"})
        or path.suffix.lower() in {".pem", ".p12", ".pfx", ".key", ".keychain-db"}
    )


def capture_workspace(
    root: Path, destination: Path, limit: int, artifacts=False, *, previous=None, hashes=None
):
    root = root.resolve()
    destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    files = destination / "files"
    files.mkdir(exist_ok=True, mode=0o700)
    result = {"root": str(root), "files": [], "deleted": [], "excluded": [], "errors": []}
    if artifacts:
        candidates = []

        def onerror(error):
            raise error

        for directory, dirs, names in os.walk(root, onerror=onerror):
            folder = Path(directory)
            for name in dirs[:]:
                path = folder / name
                relative = path.relative_to(root)
                if (
                    excluded(relative)
                    or path.is_symlink()
                    or name.endswith(".xcresult")
                    or name in {"ModuleCache.noindex", "Intermediates.noindex", "Index.noindex"}
                    or (
                        name.endswith(".build")
                        and folder.name in {"debug", "release"}
                        and (folder.parent.parent / "build.db").is_file()
                    )
                ):
                    result["excluded"].append(str(relative))
                    dirs.remove(name)
            candidates.extend((folder / name).relative_to(root) for name in names)
        result["excluded"].sort()
    else:
        status = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "ls-files",
                "--modified",
                "--deleted",
                "--others",
                "--exclude-standard",
                "-z",
            ],
            capture_output=True,
            check=True,
            timeout=GIT_TIMEOUT,
        )
        staged = subprocess.run(
            ["git", "-C", str(root), "diff", "--cached", "--no-renames", "--name-only", "-z"],
            capture_output=True,
            check=True,
            timeout=GIT_TIMEOUT,
        )
        candidates = [
            Path(os.fsdecode(p)) for p in (status.stdout + staged.stdout).split(b"\0") if p
        ]
        head = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
            timeout=GIT_TIMEOUT,
        )
        result["head"] = head.stdout.strip() if not head.returncode else None
    for relative in sorted(set(candidates), key=str):
        source = root / relative
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Unsafe workspace path")
        if (
            (artifacts and source.is_symlink())
            or excluded(relative)
            or credential_path(source, Path.home())
        ):
            result["excluded"].append(str(relative))
            continue
        if not source.exists():
            result["deleted"].append(str(relative))
            continue
        if (
            not source.is_file()
            or source.is_symlink()
            or not source.resolve().is_relative_to(root)
            or source.stat().st_size > limit
        ):
            result["errors"].append(str(relative))
            continue
        before = source.stat()
        target = files / relative
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Link only verified, immutable cache files, never the editable source.
        digest = None
        if previous and hashes and str(relative) in hashes:
            with source.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() == hashes[str(relative)]:
                    digest = hashes[str(relative)]
                    os.link(previous / "files" / relative, target)
        if digest is None:
            shutil.copyfile(source, target)
            os.chmod(target, 0o600)
            with target.open("rb") as f:
                digest = hashlib.file_digest(f, "sha256").hexdigest()
        after = source.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            result["errors"].append(str(relative))
        result["files"].append({"path": str(relative), "sha256": digest})
    atomic_json(destination / "workspace.json", result)
    return result


def verify_workspace(bundle):
    manifest = json.loads((bundle / "workspace.json").read_text())
    if manifest.get("errors"):
        raise ValueError("Workspace capture is incomplete")
    for entry in manifest["files"]:
        path = bundle / "files" / entry["path"]
        if (
            not path.is_file()
            or path.is_symlink()
            or not path.resolve().is_relative_to(bundle.resolve())
        ):
            raise ValueError("Missing or unsafe workspace content")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != entry["sha256"]:
                raise ValueError("Workspace checksum mismatch")
    return manifest


def discover_git_roots(directory):
    return [
        str(child)
        for child in directory.iterdir()
        if not child.is_symlink()
        and child.is_dir()
        and ((child / ".git").is_file() or (child / ".git/HEAD").is_file())
    ]


if __name__ == "__main__":
    print(json.dumps(discover_git_roots(Path(sys.argv[1]))))
