from pathlib import Path

CREDENTIAL_NAMES = {
    "auth.json",
    ".credentials.json",
    "credentials.json",
    "secrets.json",
    "Cookies",
    "Login Data",
    "keychain.db",
    "id_rsa",
    "id_ed25519",
}
CREDENTIAL_ROOTS = [
    ".ssh",
    ".local/state/op",
    ".local/state/1password-connect",
    ".config/1Password",
    ".config/moshi",
    "Library/Keychains",
    ".local/share/agent-chrome",
]


def credential_path(path: Path, home: Path):
    resolved = path.resolve()
    if path != resolved and credential_path(resolved, home):
        return True
    native_database = path.suffix in {".sqlite", ".db"} and any(
        resolved.is_relative_to((home / root).resolve()) for root in [".codex", ".claude", ".pi"]
    )
    return (
        native_database
        or path.name in CREDENTIAL_NAMES
        or (path.name.startswith(".env") and path.name not in {".env.tpl", ".env.example"})
        or path.suffix.lower() in {".pem", ".p12", ".pfx", ".key", ".keychain-db"}
        or any(resolved.is_relative_to((home / root).resolve()) for root in CREDENTIAL_ROOTS)
    )
