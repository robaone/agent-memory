# agent-memory

[![APLS: H-A-H](https://img.shields.io/badge/APLS-H--A--H-8250df)](https://github.com/robaone/apls)
[![CI](https://github.com/robaone/agent-memory/actions/workflows/ci.yml/badge.svg)](https://github.com/robaone/agent-memory/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

A local, SQLite-backed persistent memory skill for AI coding agents (Claude Code, OpenCode, Codex, Cursor, and custom runners).

---

## Why Agent Memory?

Most AI agents start each session from a blank slate. When a session ends or a context window compacts, history disappears. Reaching for vector databases or remote SaaS APIs adds infrastructure, network latency, and lock-in you do not need for everyday agent memory.

**Agent Memory keeps things simple and durable:**

* **Zero dependencies for core memory:** Runs on Python 3.9+ standard library (`sqlite3`, `json`, `hashlib`, `urllib`) with no `pip install` needed.
* **Zero setup required:** On first use, it automatically creates `~/.db/assistant_memory.db` with the full schema.
* **Deterministic and inspectable:** Stores metadata in indexed SQLite columns and event details in JSON. You can inspect or back up your entire memory as a single file.
* **Portable across agents:** Works as a standard agent skill (`SKILL.md` + `schemas.json` + `query_guide.md`) and from any working directory.

---

## Install (1 Minute)

Pick whichever method fits your setup:

### Option A: Agent Skills CLI

```bash
npx skills add robaone/agent-memory
```

### Option B: Clone directly with `git`

**Claude Code:**

```bash
git clone https://github.com/robaone/agent-memory.git ~/.claude/skills/agent-memory
```

**OpenCode / Codex / cross-agent skills directory:**

```bash
git clone https://github.com/robaone/agent-memory.git ~/.agents/skills/agent-memory
```

### Option C: Symlink an existing local clone

If you cloned the repository into a projects directory (for example `~/git/agent-memory`):

```bash
git clone https://github.com/robaone/agent-memory.git ~/git/agent-memory
mkdir -p ~/.claude/skills
ln -s ~/git/agent-memory ~/.claude/skills/agent-memory
```

Once installed, open your agent in any project and ask it to remember or recall something:

* *"Remember that I prefer concise commit messages and unit tests before implementation."*
* *"What notes or preferences have I saved in agent memory?"*

No config file, no `pip install`, and no manual database initialization step are required.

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
│  └─ remote_api.py        ──> Optional HTTP client      │
└───────────────┬────────────────────────────────────────┘
                │
                ▼
┌────────────────────────────────────────────────────────┐
│            SQLite Database (~/.db/assistant_memory.db) │
│                                                        │
│  ├─ event_log (Base table: full chronological history) │
│  ├─ event_log_latest_by_source (Deduplicated view)     │
│  └─ unprocessed_events (Dead-letter queue table)       │
└────────────────────────────────────────────────────────┘
```

### Hybrid JSON Storage Model
* **Indexed metadata:** `id`, `timestamp`, `type`, `tags`, `fingerprint`, `source_id`.
* **Flexible payload:** JSON text validated against `schemas.json`. Built-in types include `context_note`, `journal`, `idea`, `expense`, `health`, `ticket_status`, `action_item`, `blocker`, and `calendar_event` (custom types are also allowed).
* **Deterministic idempotency:** SHA-256 fingerprinting prevents duplicate inserts for repeated deliveries.
* **Latest state view:** `event_log_latest_by_source` returns the most recent row per `source_id` while `event_log` preserves the full append-only history.

---

## CLI Usage

You can also run the scripts directly from any folder. Set `SKILL_DIR` to match where you installed `agent-memory`:

```bash
# Claude Code (Option B / Option C):
SKILL_DIR=~/.claude/skills/agent-memory

# OpenCode / Codex / npx skills add (Option A / Option B):
# SKILL_DIR=~/.agents/skills/agent-memory
```

### Record an Event

```bash
python3 "$SKILL_DIR/scripts/record_event.py" \
  --type context_note \
  --tags '["git", "learning"]' \
  --payload '{"subject": "git branches", "content": "Always pull main before cutting a new branch."}'
```

### Query Events

```bash
python3 "$SKILL_DIR/scripts/query_events.py" \
  --type context_note \
  --tags '["git"]' \
  --limit 10
```

### Run Read-Only SQL

```bash
python3 "$SKILL_DIR/scripts/query_database.py" \
  --sql "SELECT id, timestamp, type, payload FROM event_log ORDER BY id DESC" \
  --limit 10
```

---

## Optional Configuration

By default, memory is stored in `~/.db/assistant_memory.db`. To customize paths or SQLite settings, create `~/.db/memory.json` (or point `MEMORY_DB_CONFIG_PATH` / `--config` to another file):

```json
{
  "db_path": "~/.db/assistant_memory.db",
  "backup_dir": "~/.db/backups/",
  "pragmas": {
    "journal_mode": "WAL",
    "synchronous": "NORMAL"
  }
}
```

If you want to pre-create or migrate the database explicitly, run:

```bash
python3 "$SKILL_DIR/scripts/db_init.py"
```

---

## Optional: Remote Memory API (Multi-Machine Access)

If you want another machine (such as a laptop or remote sandbox) to read and write to one primary database, you can run the lightweight HTTP API server on the host machine and point remote clients to it.

### 1. Start the API Server on the Host

Install the optional server dependencies (`fastapi` and `uvicorn`):

```bash
pip install fastapi uvicorn
python3 "$SKILL_DIR/scripts/api_server.py"
```

By default, the server listens on `127.0.0.1:8741` (configurable via `AGENT_MEMORY_HOST` and `AGENT_MEMORY_PORT`). It exposes `GET /health`, `POST /record`, `POST /query`, and `POST /sql`.

*Note: `api_server.py` has no built-in authentication. Expose it only over localhost or a private network such as Tailscale (`tailscale serve`).*

For macOS background startup, a `launchd` template is provided at `com.robaone.agent-memory.api.plist.example`.

### 2. Point Remote Clients to the Host

No extra packages are needed on the client. Set `AGENT_MEMORY_API_URL` or put `"api_url"` in `~/.db/memory.json`:

```json
{
  "api_url": "https://your-host.example.ts.net"
}
```

`record_event.py`, `query_events.py`, and `query_database.py` will send calls to the API server using the same CLI arguments and JSON output, bypassing `HTTP_PROXY` / `HTTPS_PROXY` for direct private-network access. Backup, restore, and DLQ tools remain local-only on the host.

---

## Optional: Backups and Recovery

### Automated Backups

`backup_database.py` uses SQLite's online `.backup()` API without locking active readers or writers, and prunes backups older than 7 days. All mutation scripts default to dry-run mode:

```bash
# Preview backup
python3 "$SKILL_DIR/scripts/backup_database.py"

# Execute backup
python3 "$SKILL_DIR/scripts/backup_database.py" --no-dry-run
```

A macOS `launchd` plist template is provided at `com.robaone.agent-memory.backup.plist.example`.

### Verified Restore

`restore_database.py` verifies backup integrity before restoring and takes a pre-restore safety snapshot of the active database:

```bash
# Preview restore
python3 "$SKILL_DIR/scripts/restore_database.py" ~/.db/backups/assistant_memory_backup_20260917_120000.db

# Execute restore
python3 "$SKILL_DIR/scripts/restore_database.py" ~/.db/backups/assistant_memory_backup_20260917_120000.db --no-dry-run
```

---

## Optional: Background Ingestion & Dead-Letter Queue (DLQ)

For continuous event ingestion from GCP Pub/Sub or webhook relays, install `requests` (and optionally `google-cloud-pubsub`):

```bash
pip install requests
```

* **`$SKILL_DIR/scripts/pubsub_ingest.py`:** Consumes GCP Pub/Sub or `--mock` streams, optionally structures raw text with a local Ollama model, and routes unprocessable messages to the `unprocessed_events` DLQ table.
* **`$SKILL_DIR/scripts/replay_dlq.py`:** Inspect (`--list`, `--show <ID>`) and replay (`--replay <ID> --no-dry-run`) failed events.

---

## Running Tests

Install dev/test dependencies from your clone directory and run `pytest`:

```bash
pip install -e ".[dev]"
pytest
```

---

## License

MIT License. See [LICENSE](LICENSE) for details.
