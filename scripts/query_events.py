import argparse
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from db_init import CONFIG_PATH_ENV_VAR, DEFAULT_CONFIG_PATH, get_connection
from remote_api import drop_unset, post_json, resolve_api_url
from schemas import load_schemas, parse_json_array_of_strings, parse_json_object

_TIMESTAMP_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d")


def validate_timestamp(value: str, field_name: str) -> None:
    for fmt in _TIMESTAMP_FORMATS:
        try:
            datetime.strptime(value, fmt)
            return
        except ValueError:
            continue
    raise ValueError(
        f"{field_name} must be in 'YYYY-MM-DD HH:MM:SS' or 'YYYY-MM-DD' format, got: '{value}'."
    )


def _escape_like(value: str) -> str:
    """Escape LIKE wildcard characters so the pattern matches literally."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def validate_payload_contains(payload_contains: Dict[str, Any]) -> None:
    for key, value in payload_contains.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError("payload_contains keys must be non-empty strings.")
        if not isinstance(value, (str, int, float, bool, type(None))):
            raise ValueError(
                f"payload_contains values must be JSON scalars (string, number, bool, or null); "
                f"got {type(value).__name__} for key '{key}'."
            )


def get_known_event_types() -> List[str]:
    payload_schemas = load_schemas().get("payload_schemas", {})
    if not isinstance(payload_schemas, dict):
        return []
    return sorted(payload_schemas.keys())


def decode_json_field(raw: Optional[str], default: Any) -> Any:
    if raw is None:
        return default
    try:
        return json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return default


def query_events(
    event_type: Optional[str] = None,
    tags: Optional[List[str]] = None,
    payload_contains: Optional[Dict[str, Any]] = None,
    since: Optional[str] = None,
    until: Optional[str] = None,
    limit: int = 100,
    config_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    if limit <= 0:
        raise ValueError("limit must be a positive integer.")

    tags = tags or []
    payload_contains = payload_contains or {}

    if payload_contains:
        validate_payload_contains(payload_contains)

    sql_lines = [
        "SELECT id, timestamp, type, tags, payload",
        "FROM event_log",
        "WHERE 1=1",
    ]
    params: List[Any] = []

    if event_type:
        sql_lines.append("AND type = ?")
        params.append(event_type)

    for tag in tags:
        # json.dumps encodes the tag as a quoted JSON string (e.g., '"coffee"').
        # Wildcards in the encoded value are escaped so they match literally.
        json_tag = json.dumps(tag)
        sql_lines.append("AND tags LIKE ? ESCAPE '\\'")
        params.append(f"%{_escape_like(json_tag)}%")

    for key, value in payload_contains.items():
        sql_lines.append("AND json_extract(payload, ?) = ?")
        params.append(f"$.{key}")
        params.append(value)

    if since:
        validate_timestamp(since, "since")
        sql_lines.append("AND timestamp >= ?")
        params.append(since)

    if until:
        validate_timestamp(until, "until")
        sql_lines.append("AND timestamp <= ?")
        params.append(until)

    sql_lines.append("ORDER BY timestamp DESC")
    sql_lines.append("LIMIT ?")
    params.append(limit)

    sql = "\n".join(sql_lines)

    with get_connection(read_only=True, config_path=config_path) as conn:
        rows = conn.execute(sql, params).fetchall()

    events: List[Dict[str, Any]] = []
    for row in rows:
        events.append(
            {
                "id": row["id"],
                "timestamp": row["timestamp"],
                "type": row["type"],
                "tags": decode_json_field(row["tags"], []),
                "payload": decode_json_field(row["payload"], {}),
            }
        )

    return {
        "count": len(events),
        "events": events,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Query events from assistant memory (read-only).")
    known_types = get_known_event_types()
    known_types_text = ", ".join(known_types) if known_types else "expense, health, journal"
    parser.add_argument(
        "--type",
        dest="event_type",
        help=f"Optional event type filter, for example {known_types_text}, or system.",
    )
    parser.add_argument(
        "--tags",
        dest="tags_json",
        default="[]",
        help='Optional JSON array of tags, for example ["work", "urgent"].',
    )
    parser.add_argument(
        "--payload-contains",
        dest="payload_contains_json",
        default="{}",
        help=(
            "Optional JSON object of top-level payload equality filters, for example "
            '{"merchant":"Coffee Shop","currency":"USD"}. '
            "Only top-level payload keys are supported."
        ),
    )
    parser.add_argument(
        "--since",
        dest="since",
        help=(
            "Optional lower timestamp bound (inclusive). "
            "Required format: 'YYYY-MM-DD HH:MM:SS' or 'YYYY-MM-DD'."
        ),
    )
    parser.add_argument(
        "--until",
        dest="until",
        help=(
            "Optional upper timestamp bound (inclusive). "
            "Required format: 'YYYY-MM-DD HH:MM:SS' or 'YYYY-MM-DD'."
        ),
    )
    parser.add_argument(
        "--limit",
        dest="limit",
        type=int,
        default=100,
        help="Maximum number of events to return. Defaults to 100.",
    )
    parser.add_argument(
        "--config",
        dest="config_path",
        help=(
            "Path to config JSON. Optional. If omitted, reads from env var "
            f"{CONFIG_PATH_ENV_VAR}, then defaults to {DEFAULT_CONFIG_PATH}."
        ),
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    tags = parse_json_array_of_strings(args.tags_json, "tags")
    payload_contains = parse_json_object(args.payload_contains_json, "payload_contains")
    api_url = resolve_api_url(args.config_path)
    if api_url:
        result = post_json(
            api_url,
            "/query",
            drop_unset(
                {
                    "type": args.event_type,
                    "tags": tags or None,
                    "payload_contains": payload_contains or None,
                    "since": args.since,
                    "until": args.until,
                    "limit": args.limit,
                }
            ),
        )
        print(json.dumps(result, indent=2))
        return
    result = query_events(
        event_type=args.event_type,
        tags=tags,
        payload_contains=payload_contains,
        since=args.since,
        until=args.until,
        limit=args.limit,
        config_path=args.config_path,
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
