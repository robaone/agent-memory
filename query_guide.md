# Agent Memory Query Guide

## Purpose
Use this file as a compact, high-signal lookup for querying agent memory.
Avoid loading long narrative logs into context when a filtered query can answer the question.

## Schema Source Of Truth
All schema definitions live in `schemas.json` in the repository root.

Use these paths only:
- `schemas.json -> payload_schemas`
- `schemas.json -> tool_input_schemas`

Do not define alternate schema copies in prompts or scripts.

## Event Model At A Glance
Table: `event_log`

Key fields:
- `id`: row identifier, monotonic integer.
- `timestamp`: event time in UTC text format (`YYYY-MM-DD HH:MM:SS`) from SQLite default timestamp.
- `type`: coarse event category (e.g. `expense`, `health`, `journal`, `ticket_status`, `system`).
- `tags`: JSON array encoded as text (e.g. `["work", "urgent"]`). Good for topical slicing.
- `payload`: JSON object with type-specific details.
- `fingerprint`: optional SHA-256 exact-dedup key for at-least-once ingestion.
- `source_id`: optional external entity key (e.g. ticket ID, card ID, calendar event ID) for update streams.

## Relationship Guide
Use this short rule set before querying:

1. Exact duplicate risk:
If the source can resend identical events, use `fingerprint` semantics at write time and assume duplicates are already suppressed.

2. Stateful external entities:
If an external object changes over time (e.g. a task card or ticket), multiple rows share one `source_id`.

3. Current state vs full history:
- Use `event_log_latest_by_source` view for current state per `source_id`.
- Use `event_log` table for full chronology and audit trails.

## Tool Selection
Use `query_events` when simple filters are enough:
- `type`
- `tags`
- top-level `payload_contains`
- `since` and `until`

Use `query_database` when you need:
- grouped aggregations
- joins / subqueries / window logic
- `event_log_latest_by_source`
- nested JSON extraction beyond top-level equality

## Common Retrieval Patterns

### 1) Most recent events by type
Preferred tool: `query_events`

Example args:
```json
{
  "type": "expense",
  "limit": 20
}
```

### 2) Time-bounded, tagged retrieval
Preferred tool: `query_events`

Example args:
```json
{
  "tags": ["work", "priority"],
  "since": "2026-07-01",
  "until": "2026-07-31",
  "limit": 100
}
```

### 3) Top-level payload match
Preferred tool: `query_events`

Example args:
```json
{
  "type": "expense",
  "payload_contains": {
    "currency": "USD",
    "merchant": "Coffee Shop"
  },
  "limit": 50
}
```

### 4) Current state per external source
Preferred tool: `query_database`

Example SQL:
```sql
SELECT source_id, type, payload, timestamp
FROM event_log_latest_by_source
WHERE type = ?
ORDER BY timestamp DESC
```

Example params:
```json
["ticket_status"]
```

### 5) Daily count trend
Preferred tool: `query_database`

Example SQL:
```sql
SELECT date(timestamp) AS day, COUNT(*) AS event_count
FROM event_log
WHERE type = ?
  AND timestamp >= ?
GROUP BY date(timestamp)
ORDER BY day DESC
```

Example params:
```json
["journal", "2026-07-01"]
```

### 6) Spend by category
Preferred tool: `query_database`

Example SQL:
```sql
SELECT
  json_extract(payload, '$.category') AS category,
  SUM(CAST(json_extract(payload, '$.amount') AS REAL)) AS total_amount
FROM event_log
WHERE type = 'expense'
GROUP BY json_extract(payload, '$.category')
ORDER BY total_amount DESC
```

## Safety And Correctness Notes
- Prefer bind parameters (`?`) over string interpolation.
- Keep `query_database` SQL to a single read-only statement.
- Start with narrower time bounds and small limits, then widen.
- If asking for current status of external entities, prefer `event_log_latest_by_source` before reading full history.
