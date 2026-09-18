---
name: agent-memory
description: A local, SQLite-backed event log and persistent domain memory engine for AI coding agents.
author: Ansel Robateau
version: 1.0.0
---

# Agent Memory Manager

## Overview
This skill grants the AI assistant access to a persistent, local SQLite database (`assistant_memory.db`). Use this skill whenever you need to remember context, log structured events, track state updates, or recall historical data across sessions.

The database uses a "Hybrid JSON" schema: standard queryable metadata (timestamps, event types, tags, fingerprints, source IDs) are stored in indexed columns, while domain-specific payload details are stored in a flexible JSON `payload` column.

## Runtime Configuration
The runtime config file defaults to `~/.db/memory.json` (or path specified by `MEMORY_DB_CONFIG_PATH` env var).

Required properties:
* `db_path`: path to the SQLite database file (e.g. `assistant_memory.db` or `~/.db/assistant_memory.db`)
* `query_guide_path`: path to the query guide markdown file (`query_guide.md`)
* `pragmas`: SQLite pragma settings (e.g. `{"journal_mode": "WAL", "synchronous": "NORMAL"}`)

Optional properties:
* `backup_dir`: path to the backup storage directory (defaults to `backups/` next to config)
* `pubsub`: settings for background GCP Pub/Sub streaming ingestion and local LLM structuring

## Standardized JSON Schemas
Single source of truth: `schemas.json` in the root repository folder.

All payload and tool input schema definitions are defined in:
* `schemas.json -> payload_schemas`
* `schemas.json -> tool_input_schemas`

## Tools

### 1. `record_event`
Append new events or state updates to the database with automatic deduplication.

* **Execution:** `python3 scripts/record_event.py --type <TYPE> --tags '<TAGS_JSON>' --payload '<PAYLOAD_JSON>'`
* **Input Schema:** `schemas.json -> tool_input_schemas -> record_event`
* **Payload Schema:** `schemas.json -> payload_schemas`

### 2. `query_events`
Retrieve events from the database with structured filters in read-only mode.

* **Execution:** `python3 scripts/query_events.py [--type <TYPE>] [--tags '<TAGS_JSON>'] [--payload-contains '<JSON>'] [--since <TIME>] [--until <TIME>] [--limit <N>]`
* **Input Schema:** `schemas.json -> tool_input_schemas -> query_events`

### 3. `query_database`
Execute ad-hoc read-only SQL queries (`SELECT` or `WITH ... SELECT`) for aggregations, custom joins, or reading state views.

* **Execution:** `python3 scripts/query_database.py --sql "<SQL>" [--params '<PARAMS_JSON>'] [--limit <N>]`
* **Read-only guarantee:** Opens SQLite in `mode=ro` and strictly blocks write/DDL keywords.
* **Input Schema:** `schemas.json -> tool_input_schemas -> query_database`

## Deduplicated Reads: `event_log_latest_by_source`
Stateful external entities (e.g. issue tickets, cards, calendar items) are appended to `event_log` as full audit histories sharing the same `source_id`.

The database view `event_log_latest_by_source` automatically projects only the most recent row per `source_id` (highest timestamp, broken by highest ID).

Example:
```sql
SELECT source_id, type, payload, timestamp
FROM event_log_latest_by_source
WHERE type = 'ticket_status'
ORDER BY timestamp DESC;
```

## Backups, Retention, and Restore
* **Backup:** `python3 scripts/backup_database.py [--no-dry-run]` (online non-blocking SQLite backup, 7-day retention prune)
* **Restore:** `python3 scripts/restore_database.py <BACKUP_PATH> [--no-dry-run]` (verifies integrity, creates pre-restore safety snapshot)

## Dead-Letter Queue (DLQ) & Replay
* **List DLQ:** `python3 scripts/replay_dlq.py --list`
* **Inspect:** `python3 scripts/replay_dlq.py --show <ID>`
* **Replay:** `python3 scripts/replay_dlq.py --replay <ID> --no-dry-run`
