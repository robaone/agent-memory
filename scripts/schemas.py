import json
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List

_TIMESTAMP_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d")


def validate_timestamp(value: str, field_name: str) -> None:
    if not isinstance(value, str):
        raise ValueError(
            f"{field_name} must be in 'YYYY-MM-DD HH:MM:SS' or 'YYYY-MM-DD' format."
        )
    for fmt in _TIMESTAMP_FORMATS:
        try:
            datetime.strptime(value, fmt)
            return
        except ValueError:
            continue
    raise ValueError(
        f"{field_name} must be in 'YYYY-MM-DD HH:MM:SS' or 'YYYY-MM-DD' format, got: '{value}'."
    )


def _find_schemas_path() -> Path:
    candidates = [
        Path(__file__).resolve().parent.parent / "schemas.json",
        Path(__file__).resolve().parent / "schemas.json",
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[0]


SCHEMAS_PATH = _find_schemas_path()


def parse_json_object(raw: str, field_name: str) -> Dict[str, Any]:
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as err:
        raise ValueError(f"Invalid JSON for {field_name}: {err}") from err

    if not isinstance(value, dict):
        raise ValueError(f"{field_name} must be a JSON object.")
    return value


def parse_json_array_of_strings(raw: str, field_name: str) -> List[str]:
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as err:
        raise ValueError(f"Invalid JSON for {field_name}: {err}") from err

    if not isinstance(value, list):
        raise ValueError(f"{field_name} must be a JSON array.")

    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{field_name} must only contain non-empty strings.")

    return value


@lru_cache(maxsize=1)
def load_schemas() -> Dict[str, Any]:
    if not SCHEMAS_PATH.exists():
        raise FileNotFoundError(f"Missing schema definition file: {SCHEMAS_PATH}")

    try:
        schemas = json.loads(SCHEMAS_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError as err:
        raise ValueError(f"Invalid JSON in schema definition file {SCHEMAS_PATH}: {err}") from err

    if not isinstance(schemas, dict):
        raise ValueError(f"Schema definition file {SCHEMAS_PATH} must contain a JSON object.")

    return schemas
