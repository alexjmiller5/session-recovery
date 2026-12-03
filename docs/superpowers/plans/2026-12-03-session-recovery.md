# Session Recovery Implementation Plan

> Use superpowers:executing-plans. Inline execution approved.

**Goal:** Restore recent and task-linked native conversations, attachments and unfinished work after either Mac is lost.

**Architecture:** A small collector maintains complete native session bundles and a persistent protection registry. Restic snapshots the selected bundle set to offsite encrypted repositories. Restore goes into staging first, validates content, then imports explicitly without overwriting newer conversations or executing captured commands.

**Stack:** Python 3.13, uv, pydantic, SQLite backup APIs, pytest/pytest-mock, Ruff, Restic, Nix/Home Manager, Cloudflare R2. Python's standard SQLite backup and JSON handling fit this data-oriented collector and the existing Python lifecycle integration. Go is the runner-up; its extra SQLite integration does not buy a meaningful benefit in a five-minute scheduled job. Stream files and keep ordinary CLI startup under one second where practical; do not load multi-gigabyte histories into memory.


## Global constraints

- Title Session Recovery, slug session-recovery. Public repository, no analytics, no personal content in source control.
- Adapt the mini-job template's Python packaging and Nix distribution. Replace its subscription watcher with a scheduled local backup command; no Soma subscription is needed for periodic filesystem capture.
- Operate from the installed CLI and standard state/config locations. The application contains no knowledge of 1Password or operator machine paths.
- Both Macs back up directly every five minutes while awake. Separate bucket-scoped credentials and independent repositories; use two project-owned R2 buckets if provider permissions cannot isolate repository prefixes.
- Preserve native Claude/Codex/Pi formats, semantic Herdr layout, attachments and required workspace files. Never capture auth stores, cookies or Keychain databases.
- Task links are permanent protection until explicitly released. Completed tasks do not authorize release. Unknown/incomplete inputs fail closed for cleanup.
- Carry last verified protected bundles forward if their local sources disappear. Rehydrate from offsite as necessary; no verified carry-forward means no pruning.
- Thirty-day recent unlinked window; ninety-day grace after explicit release; ninety-day initial baseline; automatic deletion initially disabled. Snapshot history retains every snapshot for one day, hourly through seven days, daily through ninety days.
- All changes go to main, committed and pushed. Tests precede implementation. Nix builds and activation on both hosts are required. No local deployment of a hosted service.

## Review focus

1. A protected source disappears or a task query fails: its last verified copy survives beyond ordinary snapshot expiry.
2. Multiple tasks and same-ID machine forks: release never drops a different association or overwrites divergent content.
3. Running JSONL/SQLite writers: capture produces valid complete records and consistent database state, or retains the prior recoverable revision.
4. Restores into a populated machine: no overwritten newer session, path traversal, credential import or automatic command execution.
5. A host dies after its last upload: an external monitor reports missing successful backups; local process uptime never substitutes for backup health.

### Task 1: Package, configuration and protection rules

**Files:** `pyproject.toml`, `flake.nix`, `nix/home-manager.nix`, `src/session_recovery/{cli,config,registry,retention}.py`, `tests/test_lifecycle.py`, `docs/spec.md`, `AGENTS.md`, `README.md`.

**Interfaces:** `SessionKey(machine, agent, native_id)`; `Protection(task_id, released_at)`; `eligible(session, now) -> bool`; atomic `Registry.load/save`; configuration supplies roots, repository and credential commands as argv arrays. Proposed CLI verbs: `config`, `status`, `list`, `backup`, `restore`, `import`, `finish`, `pin`, `release`, `check`, `maintenance`.

- [ ] Write end-user CLI tests for task completion without release, two task associations, manual pins, thirty/ninety-day boundaries, reopening and resumed activity.
- [ ] Run tests and record their expected failure before adding code.
- [ ] Scaffold from the template without its Git history, environments or caches; implement config and registry atomically under private state-directory permissions. Add package/CLI and generic installation module.
- [ ] Run tests; mutate the release/age guard and prove the tests detect it; restore the guard.
- [ ] Create public repository with description/topics, register the owning project, add profile README entry, commit and push. All template adaptation and package behavior remain generic.

### Task 2: Native discovery and complete capture

**Files:** `src/session_recovery/adapters/{claude,codex,pi,herdr,workspace}.py`, `src/session_recovery/capture.py`, `tests/test_capture.py`, `tests/test_adapters.py`.

**Interfaces:** `discover(config) -> Inventory`; `capture(session, target) -> BundleManifest`; manifests record stable identity, schema/agent versions, activity, task links, dependency paths, checksums and coverage errors. Herdr uses supported Core reads, not mutable runtime files as a live-server image.

- [ ] Test complete JSONL boundaries, Claude subagents, Pi branches, archived Codex files, SQLite WAL-consistent exports, attachment closure, malformed/missing dependencies and unsafe paths.
- [ ] Verify red tests, then implement streaming capture with session-scoped metadata and a credential exclusion boundary. Codex exports only permitted session tables/rows; detect unsupported schema changes explicitly.
- [ ] Test dirty tracked/untracked work and scratch artifacts using temporary Git repositories, bounded limits and credential/build exclusions. Record incomplete coverage instead of silently claiming success.
- [ ] Test disappeared source carry-forward and interrupted capture preserving the prior manifest; mutate the carry-forward check to prove the regression is caught.
- [ ] Run checks and commit/push.

### Task 3: Task adapter, backup and lifecycle integration

**Files:** `src/session_recovery/{tasks,backup,restic}.py`, `tests/test_tasks.py`, `tests/test_backup.py`, `.env.tpl`, `scripts/provision.py`, operator setup docs; shared agent completion integration where appropriate.

**Interfaces:** task adapter consumes a configured read-only JSON command or narrow Soma API and returns a complete paginated set of task IDs/statuses/resume links. `parse_resume(text)` recognizes supported syntax as data, never shell execution. `backup()` publishes a recoverable checkpoint only after verified Restic success.

- [ ] Test command injection, unsupported commands, incomplete pagination, unavailable source, deleted tasks, repeated UUIDs across machines, partial upload and Restic nonzero/partial-success exits.
- [ ] Implement fail-closed reconciliation and configured credential commands. Back up the protection registry, selected bundles and semantic layout together; keep baseline separate from ordinary snapshot selection.
- [ ] Register a narrow Soma consumer profile for task reads, independently enroll each host, and keep provider/operator credentials out of application code. Add Pi task-link support to the agent protocol. Completion integration records finished only, never implicit release.
- [ ] Test with a local real Restic repository, including encrypted restore and source deletion; verify a failed upload leaves the last recoverable checkpoint intact.
- [ ] Commit/push after checks.

### Task 4: Safe restore and retention maintenance

**Files:** `src/session_recovery/{restore,maintenance}.py`, `tests/test_restore.py`, `tests/test_maintenance.py`, `docs/recovery.md`.

**Interfaces:** `restore(snapshot, selection, destination)` writes only staging and validates the manifest. `import_bundle(bundle, mappings)` rejects conflicts and uses tested native layouts. Maintenance emits an explicit dry-run before any approved forget/prune operation.

- [ ] Test traversal/symlink attacks, wrong machine roots, mismatched hashes, existing newer sessions, fork conflicts, missing auth, unavailable task data and loss of a protected local bundle.
- [ ] Implement explicit selective import and root mapping. No captured commands execute. Recreate Herdr tabs only when explicitly requested and verified native resume identities exist.
- [ ] Exercise clock-controlled retention with real Restic snapshots; prove protected bundles survive beyond ninety days and unreleased links block cleanup.
- [ ] Implement integrity/restore-drill records and safe maintenance admission; deletion remains disabled by default. Run checks and commit/push.

### Task 5: Provision and install real offsite backups

**Files:** owning project's idempotent R2 provisioning script; `.env.tpl`; `nix/home-manager.nix`; nix-config flake inputs/imports; README enrollment instructions; private user configuration outside public repos.

- [ ] Test provisioning against a fake API and module evaluation before modifying real resources.
- [ ] Use the existing account to provision dedicated bucket-scoped R2 credentials and repositories for both hosts. Use the supported project-bootstrap flow for the project vault and recovery records. Store runtime credentials through the application's supported secure-storage/command seam, never plaintext caches.
- [ ] Verify required access plus a harmless cross-bucket denial. Initialize Restic encryption and verify that the independent recovery record is readable from the surviving host.
- [ ] Build the package and both Nix system configurations, commit/push, activate both hosts and verify installed commands and scheduled jobs.
- [ ] Capture the full baseline and a subsequent incremental offsite snapshot from each host. Verify content hashes, per-adapter coverage and successful remote snapshot IDs.

### Task 6: Restore drill, external alerts and copier retirement

**Files:** integration tests and operator recovery docs; optional project-owned cloud health check; old `home/herdr-takeover.nix` wiring and helper; agent lifecycle documentation.

- [ ] Test external heartbeat semantics: send success only after verified backup; fifteen-minute missed success alerts independently of the mini. Use a dedicated check on the existing monitoring provider if its supported API permits, otherwise provision the smallest owned cloud check. Laptop sleep is an explicit monitoring policy.
- [ ] On the laptop, restore real Claude, Codex and Pi sessions from R2 without reading mini source files. Verify exact native IDs, final saved turns, attachment/branch dependencies, old task-linked material and an unfinished patch; preserve all newer destination work. Use isolated native sessions and clean up only the test sessions/files created by the drill.
- [ ] Verify installed weekly integrity checks and monthly restore drills. Compare discovered task links with recoverable sessions; report every unexplained gap and keep legacy protection until resolved.
- [ ] Only after these gates pass, remove the Claude-only sync job and takeover command declaratively. Preserve mirrored files in a verified migration snapshot, rebuild affected hosts and prove the old job is gone while new R2 snapshots continue.
- [ ] Perform a fresh independent code review, fix findings, run final checks, commit/push all affected repos and verify CI. Publish results with actual coverage, snapshot IDs, restore evidence and any remaining limitations; close the implementation task only when the agreed outcome is verified.

