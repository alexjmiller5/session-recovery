from session_recovery.credentials import store_keychain


def test_native_credentials_go_through_stdin_not_process_arguments(monkeypatch):
    calls = []

    class Result:
        returncode = 0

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
