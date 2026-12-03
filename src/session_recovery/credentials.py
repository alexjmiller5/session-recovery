"""Native macOS enrollment without credentials in arguments or plaintext files."""

import json
import os
import plistlib
import re
import socket
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path


def store_keychain(values):
    lines = []
    for name, value in values.items():
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", name) or not isinstance(value, str):
            raise ValueError("Invalid credential name/value")
        if any(c in value for c in ["\n", "\r", "\x00"]):
            raise ValueError("Credential must be a single line")
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'add-generic-password -U -s "session-recovery" -a "{name}" -w "{escaped}"')
    result = subprocess.run(
        ["/usr/bin/security", "-i"],
        input="\n".join(lines) + "\n",
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    if result.returncode:
        raise ValueError("Native Keychain enrollment failed; use the logged-in desktop session")
    for name, value in values.items():
        verified = subprocess.run(
            [
                "/usr/bin/security",
                "find-generic-password",
                "-s",
                "session-recovery",
                "-a",
                name,
                "-w",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        if verified.returncode or verified.stdout.rstrip("\n") != value:
            raise ValueError("Native Keychain credential verification failed")


def receive(path):
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(90)
        connection.connect(str(path))
        body = bytearray()
        while data := connection.recv(8192):
            body.extend(data)
            if len(body) > 65536:
                raise ValueError("Enrollment payload too large")
        try:
            store_keychain(json.loads(body))
            connection.sendall(b'{"stored":true}')
        except (ValueError, OSError, subprocess.SubprocessError):
            connection.sendall(b'{"stored":false}')


def enroll(values, desktop=False):
    if not desktop:
        store_keychain(values)
        return {"stored": True}
    # This transient GUI-domain process is native enrollment state, not a daemon.
    label = "session-recovery-enrollment-" + uuid.uuid4().hex
    with tempfile.TemporaryDirectory(prefix="sr-") as directory:
        os.chmod(directory, 0o700)
        path = Path(directory) / "enroll.sock"
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(path))
            os.chmod(path, 0o600)
            listener.listen(1)
            listener.settimeout(90)
            enrollment_job = Path(directory) / "enrollment.plist"
            enrollment_job.write_bytes(
                plistlib.dumps(
                    {
                        "Label": label,
                        "RunAtLoad": True,
                        "ProgramArguments": [
                            sys.executable,
                            "-m",
                            "session_recovery.cli",
                            "credential-receive",
                            str(path),
                        ],
                    }
                )
            )
            domain = f"gui/{os.getuid()}"
            subprocess.run(
                ["/bin/launchctl", "bootstrap", domain, str(enrollment_job)],
                check=True,
                capture_output=True,
                timeout=30,
            )
            try:
                connection, _ = listener.accept()
                with connection:
                    connection.settimeout(90)
                    connection.sendall(json.dumps(values).encode())
                    connection.shutdown(socket.SHUT_WR)
                    result = json.loads(connection.recv(1024))
                    if not result.get("stored"):
                        raise ValueError("Native desktop enrollment failed")
            finally:
                subprocess.run(
                    ["/bin/launchctl", "bootout", f"{domain}/{label}"],
                    check=False,
                    capture_output=True,
                    timeout=30,
                )
    return result
