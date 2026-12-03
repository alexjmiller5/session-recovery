# Session Recovery

Encrypted offsite recovery for Claude Code, Codex, Pi and native Herdr conversations. Restic stores native session bundles, task protection, attachments and unfinished work in any supported repository, including S3-compatible object storage.

## Install and configure

The flake exports `packages.default` and `homeModules.default`. Import the Home Manager module and enable `services.session-recovery.enable`. Both the CLI and scheduled jobs run from the installed package. Alternatively build with `nix build` and run `result/bin/session-recovery`.

Create user configuration through the installed interface:

```sh
session-recovery config --stdin < user-config.json
session-recovery init
session-recovery backup --baseline
session-recovery status
```

Configuration lives under `$XDG_CONFIG_HOME/session-recovery/config.json`; recovery state is under `$XDG_STATE_HOME/session-recovery`. Set `machine` to an independent stable host identifier and `repository` to a Restic repository URL. `environment_commands` maps environment names to argv arrays whose standard output supplies each credential. Use native secure storage or a credential command; do not store secrets in the JSON file. Restic also accepts its standard environment variables. `tasks_command` must return a complete JSON array with `id`, `status`, `agent_sessions` and `deleted_at`, or configure `tasks_url` and an independently enrolled `tasks_token_command` for projected task reads. Never use an administrator credential for a background consumer.

For example, using native Keychain storage on macOS:

```json
{
  "machine": "workstation",
  "repository": "s3:https://storage.example.test/session-recovery",
  "environment_commands": {
    "RESTIC_PASSWORD": ["/usr/bin/security", "find-generic-password", "-s", "session-recovery", "-a", "password", "-w"]
  },
  "tasks_command": ["task-export", "--json"]
}
```

Enroll credentials from the native logged-in desktop session using its supported secure-storage interface. SSH shells cannot necessarily access or write the login Keychain. Reenroll replacement machines; never restore copied agent OAuth sessions. Keep the repository URL, encryption password and recovery credentials in independently accessible recovery storage. Losing the password makes Restic data unrecoverable.

## Protection and retention

Task links stay protected even after completion or cancellation. `finish --agent codex --session <uuid>` marks work done without releasing its task links. `pin <key>` adds manual protection. `release <key> --task <id> --yes` explicitly releases one association, with a ninety-day grace period. Only authorize release after the owner requests it. Other task links, manual pins, live sessions and resumed work still protect the conversation. Unknown/incomplete discovery blocks maintenance. Disappeared sources retain their last verified bundle.

Unlinked inactive sessions remain selected for thirty days. The initial baseline stays selected for ninety days. Snapshot retention adds history after selection ends. Pruning is disabled by default; `maintenance` previews its operation, and `maintenance --apply` requires explicit configuration, recent verification evidence and complete fresh discovery. This is eventual backup retention, not immediate privacy erasure.

## Recover

```sh
session-recovery restore /new/staging --snapshot latest
session-recovery import /new/staging/bundles/<bundle-id> --home /new/home
session-recovery recover-state
session-recovery check
session-recovery drill
```

Restore to a new staging directory, inspect the manifest, then import selected sessions. Existing conflicting destination files are refused. Use repeated `--map OLD=NEW` options to relocate external roots. Native clients own database schema creation; enroll/initialize them first. No saved shell commands execute during import. `recover-state` rebuilds the collector's protection state from offsite data. `drill` verifies an isolated archive restore; native conversation continuation must also be verified on the target agent version.

The five-minute schedule runs only while the host is awake. Configure a dedicated external success heartbeat so machine loss is detectable independently of the machine. Weekly integrity checks and monthly archive restore drills are installed by the module. Inspect `status` for adapter errors and missing task-linked sessions; upload success alone does not establish full coverage. Authentication stores and caches are excluded. This package does not back up unrelated personal application libraries.

## Develop

Use `just test`, `just check`, `just fmt` and `just build`. Tests use synthetic data and a real local encrypted Restic repository. Set `TEST_RESTIC` to the installed Restic executable when it is not on PATH.
