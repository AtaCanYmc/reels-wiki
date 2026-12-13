# ADR-001: SQLite Queue Engine V2

- **Status**: Accepted
- **Date**: 2026-12-14
- **Milestone**: M2 (Security & Durable Storage)
- **Backlog IDs**: `RW-011`, `RW-012`, `RW-013`

## Context

In `0.1.x`, `QueueManager` persisted queue state across two separate files:

1. `inbox/reels-queue.jsonl` (append-only state snapshots)
2. `sources/.reels_index.json` (shortcode-keyed lookup map rewritten in full on every state change)

This design works well for small vaults, but has structural limits as queue history grows:

- Rewriting `sources/.reels_index.json` on every enqueue or status transition costs O(n) disk I/O.
- `inbox/reels-queue.jsonl` grows without bound on every status transition.
- Appending to JSONL and atomically replacing the JSON index are two independent filesystem operations rather than a single atomic transaction.
- Worker crash recovery relied on resetting all `processing` rows without lease ownership or retry exhaustion tracking.

## Decision

Introduce a local SQLite Queue Engine V2 at `sources/.reels_queue.sqlite` (`../../src/reels_wiki/storage/sqlite_queue.py`):

- **WAL Mode**: Open connections with `PRAGMA journal_mode=WAL`, `PRAGMA synchronous=NORMAL`, and `PRAGMA busy_timeout=5000` for safe concurrent reads and serialized `BEGIN IMMEDIATE` writes.
- **Schema Migrations**: Track applied schema versions in `schema_migrations (version, applied_at)`.
- **Jobs Table (`jobs`)**: Stores one authoritative row per unique `shortcode` (`PRIMARY KEY`), FIFO insertion order (`seq`), `url`, `source`, `status` (`pending`, `processing`, `processed`, `skipped`, `failed`, `dead_letter`), `enqueued_at`, `updated_at`, `note_path`, `skip_reason`, `error`, `attempts`, `max_attempts`, `lease_owner`, and `lease_expires_at`.
- **Event History (`job_events`)**: Records append-only state transition events (`enqueued`, `status_change`, `leased`, `lease_expired`, `dead_letter`, `migrated`) for auditability.
- **Worker Leases & Dead-Letter Policy**: Workers can claim jobs with time-bounded leases (`acquire_lease`). Expired leases are reclaimed via `reclaim_expired_leases()`; jobs that exhaust `max_attempts` can transition to `dead_letter` instead of looping indefinitely.

## Compatibility & Migration

- **Automatic Lossless Migration**: When `inbox/reels-queue.jsonl` exists and `sources/.reels_queue.sqlite` does not, `QueueManager` automatically imports all valid JSONL snapshots (ignoring corrupt/torn lines and preserving `enqueued_at` and FIFO order) into SQLite.
- **V1 Mirroring**: During the v1 compatibility window, `QueueManager` continues mirroring writes to `inbox/reels-queue.jsonl` and `sources/.reels_index.json` so existing tools and v1 contracts continue working without disruption.
- **JSONL Export**: `SQLiteQueueStore.export_jsonl()` and `QueueManager.export_jsonl()` keep JSONL available as a portable export format.

## Rollback Strategy

Because v1 JSONL and JSON index files remain mirrored, rolling back requires only removing `sources/.reels_queue.sqlite` (and its `-wal`/`-shm` sidecars) and continuing with `inbox/reels-queue.jsonl`.
