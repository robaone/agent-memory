import argparse
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from db_init import CONFIG_PATH_ENV_VAR, DEFAULT_CONFIG_PATH, get_connection, initialize_database
from remote_api import drop_unset, post_json, resolve_api_url
from schemas import load_schemas, parse_json_array_of_strings, parse_json_object, validate_timestamp


def validate_value_type(value: Any, expected_type: str, field_name: str) -> None:
    if expected_type == "number":
        if not isinstance(value, (int, float)):
            raise ValueError(f"{field_name} must be a number.")
        return

    if expected_type == "string":
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field_name} must be a non-empty string.")
        return

    raise ValueError(f"Unsupported schema type '{expected_type}' for field {field_name}.")


def validate_standard_payload(event_type: str, payload: Dict[str, Any]) -> None:
    payload_schemas = load_schemas().get("payload_schemas", {})
    event_schema = payload_schemas.get(event_type)
    if not event_schema:
        return

    expected = set(event_schema.get("properties", {}).keys())
    actual = set(payload.keys())
    required = set(event_schema.get("required", []))
    missing = sorted(required - actual)
    extra = sorted(actual - expected) if not event_schema.get("additionalProperties", True) else []

    if missing or extra:
        parts = []
        if missing:
            parts.append(f"missing keys: {', '.join(missing)}")
        if extra:
            parts.append(f"unexpected keys: {', '.join(extra)}")
        raise ValueError(
            f"Payload schema mismatch for type '{event_type}': " + "; ".join(parts)
        )

    properties = event_schema.get("properties", {})
    for key, definition in properties.items():
        if key in payload:
            expected_type = definition.get("type")
            validate_value_type(payload[key], expected_type, f"{event_type}.{key}")


def generate_fingerprint(
    event_type: str,
    tags: List[str],
    payload: Dict[str, Any],
    source_id: Optional[str] = None,
    timestamp: Optional[str] = None,
) -> str:
    """
    Generates a deterministic SHA-256 fingerprint hash for an event.

    The hash is computed over a normalized, stable serialization of:
    - Event Type (trimmed and lowercased)
    - Tags (sorted, lowercased, and trimmed)
    - Payload (keys sorted, compact JSON format without whitespace)
    - Source ID (if present, trimmed)
    - Timestamp (if present, trimmed)

    This ensures that duplicate deliveries of the same event produce identical
    fingerprints and can be structurally deduplicated at ingest time.
    """
    norm_type = event_type.strip().lower()

    # Normalize tags: sort them, lowercase them, and strip whitespace
    norm_tags = sorted([str(t).strip().lower() for t in tags])
    tags_str = json.dumps(norm_tags, separators=(",", ":"))

    # Normalize payload: sort keys, remove whitespace separators
    payload_str = json.dumps(payload, sort_keys=True, separators=(",", ":"))

    # Normalize source_id and timestamp (use empty string if None)
    norm_source_id = source_id.strip() if source_id else ""
    norm_timestamp = timestamp.strip() if timestamp else ""

    # Combine all normalized parts into a stable seed string
    seed = (
        f"type:{norm_type}|"
        f"tags:{tags_str}|"
        f"payload:{payload_str}|"
        f"source_id:{norm_source_id}|"
        f"timestamp:{norm_timestamp}"
    )

    # Return the SHA-256 hex digest of the seed
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()


def record_event(
    event_type: str,
    tags: List[str],
    payload: Dict[str, Any],
    config_path: Optional[Union[str, Path]] = None,
    source_id: Optional[str] = None,
    fingerprint: Optional[str] = None,
    timestamp: Optional[str] = None,
) -> int:
    if not isinstance(event_type, str) or not event_type.strip():
        raise ValueError("type must be a non-empty string.")
    if not isinstance(tags, list) or any(not isinstance(tag, str) or not tag.strip() for tag in tags):
        raise ValueError("tags must only contain non-empty strings.")
    if not isinstance(payload, dict):
        raise ValueError("payload must be a JSON object.")
    if timestamp is not None:
        validate_timestamp(timestamp, "timestamp")

    validate_standard_payload(event_type, payload)

    initialize_database(config_path=config_path, quiet=True)

    # Generate the fingerprint from caller-provided fields (do not introduce a non-deterministic
    # timestamp into the hash when the caller omitted one).
    if fingerprint is None:
        fingerprint = generate_fingerprint(
            event_type=event_type,
            tags=tags,
            payload=payload,
            source_id=source_id,
            timestamp=timestamp,
        )

    # Always store a timestamp; if the caller omitted one, use current UTC for the DB row.
    if timestamp is None:
        from datetime import datetime, timezone

        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    columns = ["type", "tags", "payload"]
    values = [event_type, json.dumps(tags), json.dumps(payload)]
    if source_id is not None:
        columns.append("source_id")
        values.append(source_id)
    if fingerprint is not None:
        columns.append("fingerprint")
        values.append(fingerprint)
    if timestamp is not None:
        columns.append("timestamp")
        values.append(timestamp)

    placeholders = ", ".join("?" for _ in values)
    with get_connection(config_path=config_path) as conn:
        cursor = conn.execute(
            f"INSERT OR IGNORE INTO event_log ({', '.join(columns)}) VALUES ({placeholders})",
            values,
        )
        conn.commit()

        inserted = conn.execute("SELECT changes() AS n").fetchone()["n"]
        if inserted == 0:
            # The insert was ignored due to a constraint violation (typically duplicate fingerprint).
            # Query and return the id of the existing event.
            row = conn.execute(
                "SELECT id FROM event_log WHERE fingerprint = ?",
                (fingerprint,),
            ).fetchone()
            if row:
                return int(row["id"])
            raise RuntimeError(
                f"Insert ignored but existing row not found for fingerprint: {fingerprint}"
            )
        return int(cursor.lastrowid)


def record_unprocessed_event(
    payload: str,
    failure_reason: str,
    config_path: Optional[Union[str, Path]] = None,
    timestamp: Optional[str] = None,
) -> int:
    """
    Records an unprocessable event in the dead-letter queue (unprocessed_events table).
    """
    if not isinstance(payload, str):
        raise ValueError("payload must be a string.")
    if not isinstance(failure_reason, str) or not failure_reason.strip():
        raise ValueError("failure_reason must be a non-empty string.")

    initialize_database(config_path=config_path, quiet=True)

    if timestamp is None:
        from datetime import datetime, timezone

        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    columns = ["payload", "failure_reason", "timestamp"]
    values = [payload, failure_reason, timestamp]

    placeholders = ", ".join("?" for _ in values)
    with get_connection(config_path=config_path) as conn:
        cursor = conn.execute(
            f"INSERT INTO unprocessed_events ({', '.join(columns)}) VALUES ({placeholders})",
            values,
        )
        conn.commit()
        return int(cursor.lastrowid)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Record a new event in assistant memory.")
    parser.add_argument(
        "--type",
        required=True,
        dest="event_type",
        help="Event category, for example expense, health, journal, ticket_status, or system.",
    )
    parser.add_argument(
        "--tags",
        required=True,
        dest="tags_json",
        help='JSON array of tags, for example ["work", "urgent"].',
    )
    parser.add_argument(
        "--payload",
        required=True,
        dest="payload_json",
        help="JSON object payload for the event.",
    )
    parser.add_argument(
        "--config",
        dest="config_path",
        help=(
            "Path to config JSON. Optional. If omitted, reads from env var "
            f"{CONFIG_PATH_ENV_VAR}, then defaults to {DEFAULT_CONFIG_PATH}."
        ),
    )
    parser.add_argument(
        "--source-id",
        dest="source_id",
        help="Optional external entity key (e.g. a ticket key) for update streams.",
    )
    parser.add_argument(
        "--timestamp",
        dest="timestamp",
        help="Optional explicit timestamp (YYYY-MM-DD or YYYY-MM-DD HH:MM:SS), e.g. for backfilling historical events. Defaults to now.",
    )
    parser.add_argument(
        "--fingerprint",
        dest="fingerprint",
        help="Optional idempotency fingerprint. Must be globally unique when provided.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    tags = parse_json_array_of_strings(args.tags_json, "tags")
    payload = parse_json_object(args.payload_json, "payload")
    api_url = resolve_api_url(args.config_path)
    if api_url:
        response = post_json(
            api_url,
            "/record",
            drop_unset(
                {
                    "type": args.event_type,
                    "tags": tags,
                    "payload": payload,
                    "source_id": args.source_id,
                    "fingerprint": args.fingerprint,
                    "timestamp": args.timestamp,
                }
            ),
        )
        print(json.dumps({"status": "ok", "event_id": response["id"]}))
        return
    event_id = record_event(
        event_type=args.event_type,
        tags=tags,
        payload=payload,
        config_path=args.config_path,
        source_id=args.source_id,
        fingerprint=args.fingerprint,
        timestamp=args.timestamp,
    )
    print(json.dumps({"status": "ok", "event_id": event_id}))


if __name__ == "__main__":
    main()
