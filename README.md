# Session Recovery

Encrypted offsite recovery for Claude Code, Codex, Pi, native Herdr conversations and Rex layouts. Restic stores native session bundles, task protection, attachments and unfinished work in any supported repository, including S3-compatible object storage.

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

Set `workspace_roots` for explicit work trees. `workspace_search_roots` scans immediate child Git repositories with native Git metadata, useful when sessions start in the home directory. If discovery times out, the backup retains previously verified workspaces under that root and records incomplete coverage for the run. `artifact_roots` includes additional scratch or handoff directories. Scratch capture skips symlinks, Xcode test result directories, known build caches and SwiftPM intermediate build directories. Previously captured files remain recoverable. Unchanged content shares storage with the verified local revision, never with live files. Failed copies and failed workspace index writes discard their unpublished staging data. Oversized regular scratch files still report incomplete coverage. Workspace manifests preserve modified, staged, deleted and untracked files; authentication stores and dependency caches remain excluded.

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

macOS folder permissions are separate from credential enrollment. A background collector scanning Desktop or Documents can pause on a system permission dialog. Approve the collector's intended folder access on that Mac, using Screen Sharing for a headless host, then verify a fresh `last_success` and capture coverage with `status`. An updated executable identity can require renewed macOS approval.

## Protection and retention

Task links stay protected even after completion or cancellation. `finish --agent codex --session <uuid>` marks work done without releasing its task links. `pin <key>` adds manual protection. `release <key> --task <id> --yes` explicitly releases one association, with a ninety-day grace period. Only authorize release after the owner requests it. Other task links, manual pins, live sessions and resumed work still protect the conversation. Unknown/incomplete discovery blocks maintenance. Disappeared sources retain their last verified bundle.

Unlinked inactive sessions remain selected for thirty days. The initial baseline stays selected for ninety days. Snapshot retention adds history after selection ends. Pruning is disabled by default; `maintenance` previews its operation, and `maintenance --apply` requires explicit configuration, recent verification evidence and complete fresh discovery. The module schedules `maintenance --apply` weekly after the integrity check; it refuses to prune until `pruning_enabled` is set. After each backup, the local Restic cache is cleared under the backup lock when it exceeds `restic_cache_max_bytes` (default 2 GiB); Restic downloads what it needs again. This is eventual backup retention, not immediate privacy erasure.

## Recover

```sh
session-recovery restore /new/staging --snapshot latest
session-recovery import /new/staging/bundles/<bundle-id> --home /new/home
session-recovery recover-state
session-recovery check
session-recovery drill
```

For recovery with a separately issued read-only storage credential, supply the standard Restic environment variables and run `session-recovery --repository <repository-url> --read-only restore /new/staging`. This avoids writing repository locks. Keep this credential and each repository password accessible independently of the source machine.

Restore to a new staging directory, inspect the manifest, then import selected sessions. Every staged bundle and workspace file is verified before success is reported. Existing conflicting destination files are refused. Use repeated `--map OLD=NEW` options to relocate external roots. Native clients own database schema creation; enroll/initialize them first. Incompatible database schemas refuse import before files are written; `--transcript-only` explicitly imports conversation files while leaving metadata staged for inspection. No saved shell commands execute during import. `recover-state` rebuilds the collector's protection state from offsite data. `drill` verifies an isolated archive restore; native conversation continuation must also be verified on the target agent version.

The five-minute schedule runs only while the host is awake. Configure a dedicated external success heartbeat so machine loss is detectable independently of the machine. Weekly integrity checks and monthly archive restore drills are installed by the module. Set separate `coverage_heartbeat_command`, `integrity_heartbeat_command`, and `drill_heartbeat_command` commands in the supported user configuration. A committed snapshot signals coverage only when all local sources were verified. Set the optional `coverage_failure_command` to report incomplete coverage; `coverage_failure_threshold` (default 1) is the number of consecutive incomplete snapshots that must commit before it runs, and `status` shows the current streak as `incomplete_runs`. A scheduled job that ends in an error runs its own optional command: `failure_command` for backup, `integrity_failure_command`, `drill_failure_command` and `maintenance_failure_command`. A backup skipped because another collector holds the lock is not a failure. Applied maintenance runs `maintenance_heartbeat_command` after pruning and its integrity check pass; its failure command applies only while pruning is enabled. Every command has 30 seconds, and a failing or slow command never changes the job's result. A workspace whose Git metadata a cloud file provider has evicted from local disk is reported as "Git metadata not downloaded locally"; keep such folders downloaded or outside the synced location. The integrity check has a four-hour total time limit. It waits up to 15 minutes for a Restic lock and reads directly from the repository without building a temporary check cache. Set `integrity_backend_options` to a JSON object of Restic extended option names and string values to tune this check independently of other operations. Run `restic options` to see supported options. Integrity and restore jobs send their signals after saving verification evidence. Use native secure storage for any credentials it needs. Task references from other hosts and external cloud conversations remain recorded for a cross-host coverage audit. Inspect `status` for adapter errors and unresolved task-linked sessions; upload success alone does not establish full coverage. Authentication stores and caches are excluded. This package does not back up unrelated personal application libraries.

### Switch agents

`claude-to-codex <transcript.jsonl>` ports a Claude Code conversation into a resumable Codex rollout; `codex-to-claude <thread-id|rollout.jsonl>` does the reverse. Each prints the new conversation ID; `--cwd` sets the destination root and `--list` shows candidates. Only conversation prose carries over; tool calls, results and thinking are dropped (`codex-to-claude` keeps them in a readable archive under `~/.claude/codex-imports/<id>/`).

### Rex layouts

Set `rex_command` to `["/absolute/path/to/rex"]` in the collector configuration to include
Rex layouts in the same encrypted backups. For a server on a non-default socket, append
`"--server", "/absolute/path/to/socket"` to the list. The collector uses the existing
server and reports incomplete coverage if it is unavailable.

After restoring to staging, preview available sessions and select an exact ID before
creating a new session on the explicitly selected server:

```sh
session-recovery rex-layout /new/staging
session-recovery rex-layout /new/staging --session <session-id>
session-recovery rex-layout /new/staging --session <session-id> --server /path/to/rex.sock --apply
```

The restore keeps session and tab labels, tiled splits and ratios, pane labels and available
working directories. It opens plain shells, using the target user's home when the original
directory is unavailable. Plugin panes become plain shells and floating panes are omitted.
Import conversation bundles separately and resume the selected native conversation by ID.
The archive contains layout metadata only. Rex's own state and program restart rules
continue to handle same-host restarts. A layout inventory failure leaves prior encrypted
snapshots available.

## Develop

Use `just test`, `just check`, `just fmt` and `just build`. Tests use synthetic data and a real local encrypted Restic repository. Set `TEST_RESTIC` to the installed Restic executable when it is not on PATH.

### Native startup recovery checkpoint

A complete backup with eligible native Herdr panes includes a versioned
`herdr-resume.json` in its encrypted snapshot. After Restic acknowledges the
snapshot, the collector also publishes the checkpoint separately in the local
recovery state directory. An empty inventory, changing layout, unconfirmed
native process, missing transcript, or incomplete backup leaves the last local
checkpoint in place. The existing `herdr.json` remains available for manual
layout recovery.

Eligibility requires a local tab and a uniquely registered native identity
with a confirmed foreground process and a freshly verified transcript bundle.
Plain, remote, closed and finished panes are excluded. A recorded finish stays
excluded after later transcript writes. Mixed tabs retain the eligible split
structure. Plans use the exact saved working directory and generate native
resume arguments from identity. The same-host planner verifies the current
Core document version, tab, space, close archive and finish registry before
returning a plan.

The headless adapter handles same-host recovery during an exclusive startup
window. It binds the checkpoint to the local Core identity and checks for
loss at the original terminal address using Core's loss reason or its
replacement of the original root process with a kept shell. The adapter
preserves existing live sessions. It writes durable intents before launch
and attachment, reuses only the exact registered terminal it owns, and
attaches with the current document version. A version conflict leaves the
newer layout intact. An uncertain launch with no matching terminal requires
reconciliation before it can be retried.

Enablement requires a startup caller that can establish the exclusive window.
Checkpoints without Core and root-process evidence require a fresh complete
backup. After Core acknowledges attachment, the adapter saves its exact
version and terminal ownership with the launch intent. A later loss can
start a new attempt only when a fresh checkpoint identifies that terminal
in its acknowledged slot and Core proves its process was lost. The new
intent preserves the previous attempt. Older or uncertain receipts require
manual reconciliation. Replacement recovery requires explicit destination designation,
source fencing, separately enrolled native sign-in, and a verified staged
backup with destination path mappings.
