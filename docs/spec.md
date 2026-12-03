# Recovery requirements

The collector shall preserve native Claude Code, Codex and Pi conversations without copying authentication stores.

When a task references a native session, the registry shall retain its bundle until every task association is explicitly released and its ninety-day grace expires.

When a session resumes or a released task reopens, the registry shall cancel release.

When a source disappears, the collector shall retain its last verified bundle and dependencies.

The collector shall back up recent unlinked sessions, native Herdr layout metadata, configured scratch artifacts and unfinished Git working files.

When discovery is incomplete, the collector shall report the gap and refuse destructive maintenance.

The archive shall use Restic encryption and support independent read-only recovery credentials.

The restore command shall write to new staging and verify bundle and workspace integrity before reporting success.

The import command shall preflight native database compatibility and refuse conflicting destination files.

The layout command shall require restored native identities and an explicit destination space before launching known resume commands.

The package shall provide generic configuration, native secure credential enrollment and a declarative Home Manager schedule.

Automatic pruning shall remain disabled until explicitly enabled with recent integrity and restore evidence.
