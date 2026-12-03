import importlib.util
from pathlib import Path

import httpx


def test_bootstrap_field_manifest_is_line_delimited():
    import json
    import subprocess
    import sys

    script = Path(__file__).parents[1] / "scripts/provision.py"
    fields = subprocess.check_output(
        [sys.executable, str(script), "--list"], text=True
    ).splitlines()
    batches = json.loads(
        subprocess.check_output([sys.executable, str(script), "--batches"], text=True)
    )
    assert "recovery" in batches
    assert all(field in fields for group in batches.values() for field in group)


def test_bucket_credentials_are_scoped_and_minted_for_one_caller():
    spec = importlib.util.spec_from_file_location(
        "provision", Path(__file__).parents[1] / "scripts/provision.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    seen = []

    def request(r):
        import json

        seen.append((r.method, r.url.path, json.loads(r.content) if r.content else None))
        if r.method == "GET" and "buckets/" in r.url.path:
            return httpx.Response(404, json={"success": False})
        if r.url.path.endswith("permission_groups"):
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "result": [
                        {"name": "Workers R2 Storage Bucket Item Write", "id": "permission"}
                    ],
                },
            )
        if r.url.path.endswith("/tokens"):
            return httpx.Response(
                200, json={"success": True, "result": {"id": "access", "value": "token-value"}}
            )
        return httpx.Response(200, json={"success": True, "result": {}})

    client = httpx.Client(
        base_url="https://example.test/client/v4/", transport=httpx.MockTransport(request)
    )
    result = module.mint_repository(client, "account", "session-recovery-primary")
    token = next(body for method, path, body in seen if path.endswith("/tokens"))
    assert token["policies"][0]["resources"] == {
        "com.cloudflare.edge.r2.bucket.account_default_session-recovery-primary": "*"
    }
    assert result["ACCESS_KEY_ID"] == "access"
    assert (
        result["REPOSITORY"]
        == "s3:https://account.r2.cloudflarestorage.com/session-recovery-primary"
    )
    assert len(result["PASSWORD"]) >= 40


def test_operator_recovery_credential_is_independent_and_read_only():
    import json

    spec = importlib.util.spec_from_file_location(
        "provision", Path(__file__).parents[1] / "scripts/provision.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    policies = []

    def request(r):
        if r.url.path.endswith("permission_groups"):
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "result": [{"name": "Workers R2 Storage Bucket Item Read", "id": "read-only"}],
                },
            )
        policies.append(json.loads(r.content)["policies"])
        return httpx.Response(
            200, json={"success": True, "result": {"id": "operator", "value": "independent"}}
        )

    client = httpx.Client(base_url="https://example.test/", transport=httpx.MockTransport(request))
    values = module.mint_reader(client, "account", "session-recovery")
    assert values["RECOVERY_ACCESS_KEY_ID"] == "operator"
    assert policies[0][0]["permission_groups"] == [{"id": "read-only"}]
    assert len(policies[0][0]["resources"]) == 2
