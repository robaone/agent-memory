---
name: agent-memory
description: A local, SQLite-backed event log and persistent domain memory engine for AI coding agents.
author: Ansel Robateau
version: 1.1.0
---

# Agent Memory Manager

## Overview
This skill gives you access to a persistent, local SQLite database (`assistant_memory.db`). Use it whenever the user asks you to remember context, log structured events, track state updates, or recall historical data across sessions.

The database uses a "Hybrid JSON" schema: queryable metadata (timestamps, event types, tags, fingerprints, source IDs) lives in indexed columns, while event-specific details live in a JSON `payload` column.

## Locating Skill Files
All scripts (`scripts/*.py`), `schemas.json`, and `query_guide.md` live in the skill directory containing this `SKILL.md`, not in the user's current working directory.

Always invoke scripts by referencing the path to this skill folder (for example `<SKILL_DIR>/scripts/record_event.py`), regardless of the workspace you are currently running in.

## Zero-Config Defaults & Runtime Configuration
Core memory works with zero configuration and zero third-party packages (Python 3.9+ standard library only):

* If `~/.db/memory.json` does not exist (and neither `--config` nor `MEMORY_DB_CONFIG_PATH` is set), scripts default to `~/.db/assistant_memory.db` (with backups in `~/.db/backups/` and `WAL`/`NORMAL` pragmas).
* The database and schema are created automatically on the first read (`query_events.py`, `query_database.py`) or write (`record_event.py`).

Optional `~/.db/memory.json` (or `MEMORY_DB_CONFIG_PATH`):

* `db_path`: path to the SQLite database file
* `query_guide_path`: optional path to `query_guide.md`
* `backup_dir`: optional backup directory (relative paths resolve relative to `memory.json`)
* `pragmas`: optional SQLite pragma settings (`{"journal_mode": "WAL", "synchronous": "NORMAL"}`)
* `api_url`: optional remote API server URL (see Remote Mode below)
* `pubsub`: optional settings for background GCP Pub/Sub streaming ingestion

## Standardized JSON Schemas
Single source of truth: `schemas.json` in this skill folder.

* `schemas.json -> payload_schemas`
* `schemas.json -> tool_input_schemas`

Read `query_guide.md` in this skill folder for SQL query patterns and table/view details.

## Core Tools

### 1. `record_event`
Append new events or state updates with automatic SHA-256 deduplication.

* **Execution:** `python3 <SKILL_DIR>/scripts/record_event.py --type <TYPE> --tags '<TAGS_JSON>' --payload '<PAYLOAD_JSON>' [--source-id <KEY>] [--timestamp <TIME>]`
* **Input Schema:** `schemas.json -> tool_input_schemas -> record_event`
* **Payload Schema:** `schemas.json -> payload_schemas`

### 2. `query_events`
Retrieve events with structured filters in read-only mode.

* **Execution:** `python3 <SKILL_DIR>/scripts/query_events.py [--type <TYPE>] [--tags '<TAGS_JSON>'] [--payload-contains '<JSON>'] [--since <TIME>] [--until <TIME>] [--limit <N>]`
* **Input Schema:** `schemas.json -> tool_input_schemas -> query_events`
* **Notes:** `payload_contains` matches top-level payload keys only. `since` and `until` must use `YYYY-MM-DD HH:MM:SS` or `YYYY-MM-DD`.

### 3. `query_database`
Execute ad-hoc read-only SQL queries (`SELECT` or `WITH ... SELECT`) for aggregations, custom joins, or reading state views.

* **Execution:** `python3 <SKILL_DIR>/scripts/query_database.py --sql "<SQL>" [--params '<PARAMS_JSON>'] [--limit <N>]`
* **Read-only guarantee:** Opens SQLite in `mode=ro` and rejects any write or DDL statement.
* **Input Schema:** `schemas.json -> tool_input_schemas -> query_database`

## Deduplicated Reads: `event_log_latest_by_source`
Stateful external entities (for example issue tickets, task cards, or calendar items) are appended to `event_log` as full audit histories sharing the same `source_id`.

The `event_log_latest_by_source` view returns only the most recent row per `source_id` (highest `timestamp`, ties broken by highest `id`), excluding rows with a `NULL` `source_id`.

```sql
SELECT source_id, type, payload, timestamp
FROM event_log_latest_by_source
WHERE type = 'ticket_status'
ORDER BY timestamp DESC;
```

## Remote Mode (Memory Hosted on Another Machine)
On a machine without the local database, point the tools at a host running `scripts/api_server.py`. Remote mode activates when either of these is set, checked in this order:

1. The `AGENT_MEMORY_API_URL` environment variable.
2. An `api_url` key in `~/.db/memory.json` (no `db_path` needed in a remote-only config):

```json
{
  "api_url": "https://your-host.example.ts.net"
}
```

In remote mode, `record_event.py`, `query_events.py`, and `query_database.py` accept the same CLI arguments and print the same JSON output, forwarding requests to `/record`, `/query`, and `/sql` on the host.

* Requests bypass `HTTP_PROXY` and `HTTPS_PROXY` so private tailnet hosts are reached directly.
* A `4xx` response raises `ValueError` with the server `detail`. A `5xx` response or unreachable host raises `RemoteApiError`.
* Backup, restore, DLQ replay, and Pub/Sub ingestion remain local-only on the host.
* `api_server.py` has no built-in authentication: bind it to localhost or a private tailnet only.

## Backups, Retention, and Restore
* **Backup:** `python3 <SKILL_DIR>/scripts/backup_database.py [--no-dry-run]` (online non-blocking SQLite `.backup()`, 7-day retention prune; defaults to dry-run)
* **Restore:** `python3 <SKILL_DIR>/scripts/restore_database.py <BACKUP_PATH> [--no-dry-run]` (verifies integrity, saves pre-restore snapshot; defaults to dry-run)

## Background Ingestion & Dead-Letter Queue (DLQ)
Optional background ingestion requires `requests` (and optionally `google-cloud-pubsub`).

* **Ingest:** `python3 <SKILL_DIR>/scripts/pubsub_ingest.py [--mock] [--no-llm] [--no-dry-run]`
* **List DLQ:** `python3 <SKILL_DIR>/scripts/replay_dlq.py --list`
* **Inspect:** `python3 <SKILL_DIR>/scripts/replay_dlq.py --show <ID>`
* **Replay:** `python3 <SKILL_DIR>/scripts/replay_dlq.py --replay <ID> --no-dry-run`
