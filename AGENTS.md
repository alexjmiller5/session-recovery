# Session Recovery

Generic Python CLI for native coding agent recovery. Restic owns encryption, deduplication and storage. Local collectors preserve native conversation bundles and task protection. Package and Home Manager module own installation and scheduling. No analytics.

Python is used for streaming JSON and consistent SQLite backup APIs. Go is the runner-up; avoiding another SQLite integration is useful for this workload. No provider or secret-store knowledge belongs in product code. Operator provisioning belongs in scripts. Resources and credentials belong exclusively to this project; consumers use supported APIs.

Use uv, pytest and Ruff. Tests first. Run just test and just check. State/config are user data in XDG directories, never the repository. Keep public code and fixtures free of personal paths, data and identifiers. Never delete protected bundles because their source disappeared. Native imports must not overwrite newer destination sessions. Never execute stored resume commands or restore authentication stores. Snapshot and coverage heartbeats use separate optional commands. Only a committed snapshot with complete local coverage runs the coverage success command. A committed snapshot with incomplete coverage runs the separate optional failure command. Scheduled integrity checks and restore drills have separate optional heartbeats after saving verification evidence. Integrity checks wait up to 15 minutes for a Restic lock. Manual verification stays separate. Do not enable automatic pruning without verified restore evidence.

Backup and registry recovery share a collector lock for the bundle cache and snapshot. Routine registry updates use a separate write lock. Backup reads files and uploads outside the registry lock, then uses the current registry for its short write transaction. Reuse bundle verification only within the same collection pass.

Rex layout capture is opt-in. Archive only semantic fields from the official CLI. Recreate tiled layouts as plain shells in a fresh Rex session on an explicit server. Rex's native restart state stays under Rex's ownership.

The optional Soma adapter is an approved consumer of its supported task API. Its independently enrolled `session-recovery-v1` credential has only `tables:read:tasks:id/status/agent_sessions/deleted_at/hub_at`. Each collector has its own revocable credential in native secure storage. It never reads Soma's backing infrastructure or uses an administrator token. Rotation or deletion affects only that collector; repository data and other projects remain independent.
