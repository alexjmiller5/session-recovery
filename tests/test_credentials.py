from session_recovery.credentials import store_keychain


def test_native_credentials_go_through_stdin_not_process_arguments(monkeypatch):
    calls = []

    class Result:
        returncode = 0
        stdout = "sensitive-test-value"

    def run(args, **kwargs):
        calls.append((args, kwargs))
        return Result()

    monkeypatch.setattr("session_recovery.credentials.subprocess.run", run)
    store_keychain({"RESTIC_PASSWORD": "sensitive-test-value"})
    args, kwargs = calls[0]
    assert args == ["/usr/bin/security", "-i"]
    assert "sensitive-test-value" not in str(args)
    assert "sensitive-test-value" in kwargs["input"]
    assert "session-recovery" in kwargs["input"]


def test_interactive_security_success_without_stored_value_is_failure(monkeypatch):
    import types

    import pytest

    replies = iter(
        [types.SimpleNamespace(returncode=0), types.SimpleNamespace(returncode=44, stdout="")]
    )
    monkeypatch.setattr(
        "session_recovery.credentials.subprocess.run", lambda *a, **kw: next(replies)
    )
    with pytest.raises(ValueError, match="verification"):
        store_keychain({"RESTIC_PASSWORD": "not-stored"})
