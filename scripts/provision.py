#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = ["httpx>=0.28"]
# ///
"""Operator-only provisioning. Secrets are emitted only to the bootstrap pipe."""

import argparse
import hashlib
import json
import os
import secrets

import httpx

FIELDS = ["REPOSITORY", "ACCESS_KEY_ID", "SECRET_ACCESS_KEY", "PASSWORD", "HEARTBEAT_URL"]
BATCHES = {
    host.lower(): [f"{host}_{field}" for field in FIELDS] for host in ["PRIMARY", "SECONDARY"]
}

BATCHES["recovery"] = ["RECOVERY_ACCESS_KEY_ID", "RECOVERY_SECRET_ACCESS_KEY"]


def api(client, method, path, body=None):
    response = client.request(method, path, json=body)
    response.raise_for_status()
    result = response.json()
    if not result.get("success"):
        raise RuntimeError("Provider rejected provisioning operation")
    return result["result"]


def mint_repository(client, account, bucket):
    endpoint = f"accounts/{account}/r2/buckets/{bucket}"
    response = client.get(endpoint)
    if response.status_code == 404:
        api(client, "POST", f"accounts/{account}/r2/buckets", {"name": bucket})
    else:
        response.raise_for_status()
    permissions = api(client, "GET", f"accounts/{account}/tokens/permission_groups")
    permission = next(
        p["id"] for p in permissions if p["name"] == "Workers R2 Storage Bucket Item Write"
    )
    token = api(
        client,
        "POST",
        f"accounts/{account}/tokens",
        {
            "name": bucket + "-writer",
            "policies": [
                {
                    "effect": "allow",
                    "resources": {f"com.cloudflare.edge.r2.bucket.{account}_default_{bucket}": "*"},
                    "permission_groups": [{"id": permission}],
                }
            ],
        },
    )
    return {
        "REPOSITORY": f"s3:https://{account}.r2.cloudflarestorage.com/{bucket}",
        "ACCESS_KEY_ID": token["id"],
        "SECRET_ACCESS_KEY": hashlib.sha256(token["value"].encode()).hexdigest(),
        "PASSWORD": secrets.token_urlsafe(48),
    }


def mint_reader(client, account, prefix):
    permissions = api(client, "GET", f"accounts/{account}/tokens/permission_groups")
    permission = next(
        p["id"] for p in permissions if p["name"] == "Workers R2 Storage Bucket Item Read"
    )
    token = api(
        client,
        "POST",
        f"accounts/{account}/tokens",
        {
            "name": prefix + "-recovery-reader",
            "policies": [
                {
                    "effect": "allow",
                    "permission_groups": [{"id": permission}],
                    "resources": {
                        f"com.cloudflare.edge.r2.bucket.{account}_default_{prefix}-{role}": "*"
                        for role in ["primary", "secondary"]
                    },
                }
            ],
        },
    )
    return {
        "RECOVERY_ACCESS_KEY_ID": token["id"],
        "RECOVERY_SECRET_ACCESS_KEY": hashlib.sha256(token["value"].encode()).hexdigest(),
    }


def heartbeat(host):
    with httpx.Client(
        headers={"X-Api-Key": os.environ["HEALTHCHECKS_API_KEY"]}, timeout=30
    ) as client:
        response = client.post(
            "https://healthchecks.io/api/v3/checks/",
            json={
                "name": f"Session Recovery {host.title()}",
                "tags": "session-recovery",
                "timeout": 600,
                "grace": 300,
                "unique": ["name", "tags"],
            },
        )
        response.raise_for_status()
        return response.json()["ping_url"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--batches", action="store_true")
    parser.add_argument("--batch", choices=list(BATCHES))
    parser.add_argument("--field")
    args = parser.parse_args()
    if args.list:
        print("\n".join(f for fields in BATCHES.values() for f in fields))
    elif args.batches:
        print(json.dumps(BATCHES))
    elif args.batch:
        with httpx.Client(
            base_url="https://api.cloudflare.com/client/v4/",
            headers={"Authorization": "Bearer " + os.environ["CLOUDFLARE_API_TOKEN"]},
            timeout=60,
        ) as client:
            if args.batch == "recovery":
                values = mint_reader(
                    client,
                    os.environ["CLOUDFLARE_ACCOUNT_ID"],
                    os.environ.get("SESSION_RECOVERY_BUCKET_PREFIX", "session-recovery"),
                )
            else:
                values = mint_repository(
                    client,
                    os.environ["CLOUDFLARE_ACCOUNT_ID"],
                    os.environ.get("SESSION_RECOVERY_BUCKET_PREFIX", "session-recovery")
                    + "-"
                    + args.batch,
                )
                values["HEARTBEAT_URL"] = heartbeat(args.batch)
                values = {f"{args.batch.upper()}_{key}": value for key, value in values.items()}
        print(json.dumps(values))
    else:
        parser.error("Use --batch to provision one independently revocable caller")


if __name__ == "__main__":
    main()
