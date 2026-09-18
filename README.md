# agent-memory

[![APLS: H-A-H](https://img.shields.io/badge/APLS-H--A--H-8250df)](https://github.com/robaone/apls)
[![CI](https://github.com/robaone/agent-memory/actions/workflows/ci.yml/badge.svg)](https://github.com/robaone/agent-memory/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

A lightweight, local, SQLite-backed persistent domain memory engine for AI coding agents (Claude Code, OpenCode, Cursor, and custom runners).

---

## Why Agent Memory?

Most AI agents operate as stateless prediction engines. When a session ends or a context window compacts, history disappears. Standard industry solutions often reach for complex vector databases, remote SaaS memory APIs, or heavy graph databases that introduce network latency, non-deterministic retrieval, and operational overhead.

**Agent Memory takes a simpler, more durable approach:**
* **Memory doesn't have to be complicated:** An append-only key-value event log with dynamic search is enough for the vast majority of agent memory tasks.
* **Deterministic & inspectable:** Uses a standard local SQLite database with indexed metadata columns and JSON payloads. You can inspect your agent's memory with standard SQL tools at any time.
* **Trivial backups & portability:** Backing up your agent's entire lifetime memory is a single file copy or online backup command.
* **Zero inbound exposure:** Agents run locally on your machine, interacting with your filesystem and tools without exposing network ports or services to the public internet.

---

## Architecture

```
┌────────────────────────────────┐
│   AI Agent / Runner            │
│  (Claude Code, OpenCode, etc.) │
└───────────────┬────────────────┘
                │ Invokes tools via SKILL.md
                ▼
┌────────────────────────────────────────────────────────┐
│                   agent-memory                         │
│                                                        │
│  ├─ record_event.py      ──> Appends & deduplicates    │
│  ├─ query_events.py      ──> Structured read-only query│
│  ├─ query_database.py    ──> Read-only SQL / Views     │
│  ├─ backup_database.py   ──> SQLite online backup      │
│  ├─ restore_database.py  ──> Verified safety restore   │
│  └─ replay_dlq.py        ──> Dead-letter queue manager │
└───────────────┬────────────────────────────────────────┘
                │
                ▼
┌────────────────────────────────────────────────────────┐
│             SQLite Database (~/.db/assistant_memory.db) │
│                                                        │
│  ├─ event_log (Base table: full chronological history) │
│  ├─ event_log_latest_by_source (Deduplicated view)     │
│  └─ unprocessed_events (Dead-letter queue table)       │
└────────────────────────────────────────────────────────┘
```

### Hybrid JSON Storage Model
* **Indexed metadata:** `id`, `timestamp`, `type`, `tags`, `fingerprint`, `source_id`.
* **Flexible payload:** `payload` (JSON text validated against `schemas.json`).
* **Deterministic idempotency:** SHA-256 fingerprinting prevents duplicate inserts for at-least-once message streams.
* **Stateful entity projections:** The `event_log_latest_by_source` view automatically exposes the most recent state per external entity (e.g., card ID, ticket key, event ID), while `event_log` preserves the complete immutable history.

---

## Quickstart

### 1. Installation

Clone the repository and install required dependencies:

```bash
git clone https://github.com/robaone/agent-memory.git
cd agent-memory
pip install -r requirements.txt
```

### 2. Configuration

Create your local runtime configuration file at `~/.db/memory.json`:

```json
{
  "db_path": "~/.db/assistant_memory.db",
  "query_guide_path": "query_guide.md",
  "backup_dir": "~/.db/backups/",
  "pragmas": {
    "journal_mode": "WAL",
    "synchronous": "NORMAL"
  }
}
```

*Note: You can override the configuration path at any time using the `MEMORY_DB_CONFIG_PATH` environment variable or the `--config` CLI option.*

### 3. Initialize the Database

```bash
python3 scripts/db_init.py
```

---

## CLI & Tool Usage

### Recording Events

Append a structured event to memory:

```bash
python3 scripts/record_event.py \
  --type expense \
  --tags '["food", "coffee"]' \
  --payload '{"amount": 4.75, "merchant": "Local Cafe", "category": "Food", "currency": "USD"}'
```

### Querying Events

Retrieve events with structured filtering:

```bash
python3 scripts/query_events.py \
  --type expense \
  --tags '["coffee"]' \
  --payload-contains '{"currency": "USD"}' \
  --limit 10
```

### Ad-hoc Read-Only SQL Queries

Execute arbitrary read-only SQL queries with automatic mutation protection and result limits:

```bash
python3 scripts/query_database.py \
  --sql "SELECT source_id, type, payload, timestamp FROM event_log_latest_by_source WHERE type = ?" \
  --params '["ticket_status"]'
```

---

## Backups and Recovery

### Automated Backups
The backup script performs a safe SQLite online backup (`sqlite3` `.backup()` API) without locking active database readers or writers, and automatically prunes backups older than 7 days:

```bash
# Safe preview (dry-run)
python3 scripts/backup_database.py

# Execute backup
python3 scripts/backup_database.py --no-dry-run
```

For macOS users, a launchd plist template is provided at `com.robaone.agent-memory.backup.plist.example`.

### Verified Restore Procedure
The restore script verifies database integrity before applying changes and automatically takes a pre-restore safety snapshot of the active database before replacing it:

```bash
# Preview restore
python3 scripts/restore_database.py ~/.db/backups/assistant_memory_backup_20260917_120000.db

# Execute restore
python3 scripts/restore_database.py ~/.db/backups/assistant_memory_backup_20260917_120000.db --no-dry-run
```

---

## Background Ingestion & Dead-Letter Queue (DLQ)

### Streaming Ingestion (`pubsub_ingest.py`)
For continuous event consumption (e.g. Pub/Sub streaming, webhook relays):
* Supports GCP Cloud Pub/Sub subscriptions or mock offline test streams.
* Optional local LLM structuring via Ollama (e.g. `llama3.1:8b`) to normalize unstructured text into schemas.
* Unprocessable or malformed messages are captured into the dead-letter queue (`unprocessed_events`) table rather than being dropped.

### DLQ Operator CLI (`replay_dlq.py`)
```bash
# List all events in DLQ
python3 scripts/replay_dlq.py --list

# Inspect an unprocessable event
python3 scripts/replay_dlq.py --show 1

# Replay an event after schema updates
python3 scripts/replay_dlq.py --replay 1 --no-dry-run
```

---

## Using as an Agent Skill

To install `agent-memory` into Claude Code, OpenCode, or Cursor:

1. Copy or link this repository to your skills directory (e.g. `~/.claude/skills/agent-memory` or your workspace skills directory).
2. The agent will read `SKILL.md`, `schemas.json`, and `query_guide.md` to autonomously query, record, and maintain domain memory across sessions.

---

## Running Tests

Run the test suite using `pytest`:

```bash
pytest
```

---

## License

MIT License. See [LICENSE](LICENSE) for details.
