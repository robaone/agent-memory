import argparse
import json
import os
import sqlite3
from pathlib import Path
from typing import Optional, Tuple, Union

DEFAULT_CONFIG_PATH = Path("~/.db/memory.json")
CONFIG_PATH_ENV_VAR = "MEMORY_DB_CONFIG_PATH"
JOURNAL_MODE_ALLOWED = {"DELETE", "TRUNCATE", "PERSIST", "MEMORY", "WAL", "OFF"}
SYNCHRONOUS_ALLOWED = {"OFF", "NORMAL", "FULL", "EXTRA", "0", "1", "2", "3"}


def default_config() -> dict:
    default_db_dir = Path.home() / ".db"
    return {
        "db_path": str(default_db_dir / "assistant_memory.db"),
        "backup_dir": str(default_db_dir / "backups"),
        "pragmas": {
            "journal_mode": "WAL",
            "synchronous": "NORMAL",
        },
    }


def resolve_config_path(config_path: Optional[Union[str, Path]] = None) -> Path:
    if config_path is not None:
        candidate = Path(config_path)
    else:
        env_config_path = os.getenv(CONFIG_PATH_ENV_VAR)
        candidate = Path(env_config_path) if env_config_path else DEFAULT_CONFIG_PATH

    return candidate.expanduser().resolve()


def load_config(config_path: Optional[Union[str, Path]] = None) -> Tuple[dict, Path]:
    resolved_config_path = resolve_config_path(config_path)
    explicit_config = config_path is not None or bool((os.getenv(CONFIG_PATH_ENV_VAR) or "").strip())

    if not resolved_config_path.exists():
        if not explicit_config:
            return default_config(), resolved_config_path
        raise FileNotFoundError(
            f"Missing database config file: {resolved_config_path}. "
            "Create it with at least {'db_path': '<path-to-db-file>'}."
        )

    try:
        config = json.loads(resolved_config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as err:
        raise ValueError(f"Invalid JSON in {resolved_config_path}: {err}") from err

    if not isinstance(config, dict):
        raise ValueError(f"Config in {resolved_config_path} must be a JSON object.")

    if "db_path" not in config:
        if "api_url" in config:
            raise ValueError(
                f"Config in {resolved_config_path} is configured for remote mode ('api_url') "
                "and does not include 'db_path'. Local database commands require 'db_path'."
            )
        raise ValueError(f"Config in {resolved_config_path} must include 'db_path'.")

    if not isinstance(config["db_path"], str) or not config["db_path"].strip():
        raise ValueError(
            f"Config key 'db_path' in {resolved_config_path} must be a non-empty string."
        )

    if "query_guide_path" in config and config["query_guide_path"] is not None:
        if not isinstance(config["query_guide_path"], str) or not config["query_guide_path"].strip():
            raise ValueError(
                f"Config key 'query_guide_path' in {resolved_config_path} must be a non-empty string."
            )

    pragmas = config.get("pragmas", {})
    if pragmas is not None and not isinstance(pragmas, dict):
        raise ValueError(
            f"Config key 'pragmas' in {resolved_config_path} must be an object when provided."
        )

    return config, resolved_config_path


def resolve_db_path(config: dict, config_path: Path) -> Path:
    db_path = Path(config["db_path"]).expanduser()
    if not db_path.is_absolute():
        db_path = (config_path.parent / db_path).resolve()
    return db_path


def normalize_pragma_value(name: str, value: object, allowed: set[str]) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"PRAGMA value for '{name}' must be a non-empty string.")

    normalized = value.strip().upper()
    if normalized not in allowed:
        allowed_values = ", ".join(sorted(allowed))
        raise ValueError(
            f"Invalid PRAGMA value for '{name}': '{value}'. Allowed values: {allowed_values}."
        )
    return normalized


def get_connection(
    read_only: bool = False, config_path: Optional[Union[str, Path]] = None
) -> sqlite3.Connection:
    config, resolved_config_path = load_config(config_path)
    db_path = resolve_db_path(config, resolved_config_path)
    if read_only and (not db_path.exists() or db_path.stat().st_size == 0):
        initialize_database(config_path=config_path, quiet=True)
    uri = f"file:{db_path.absolute()}?mode=ro" if read_only else f"file:{db_path.absolute()}"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row

    if not read_only:
        pragmas = config.get("pragmas", {}) or {}
        journal_mode = normalize_pragma_value(
            "journal_mode", pragmas.get("journal_mode", "WAL"), JOURNAL_MODE_ALLOWED
        )
        synchronous = normalize_pragma_value(
            "synchronous", pragmas.get("synchronous", "NORMAL"), SYNCHRONOUS_ALLOWED
        )
        conn.execute(f"PRAGMA journal_mode = {journal_mode};")
        conn.execute(f"PRAGMA synchronous = {synchronous};")
    return conn


def initialize_database(
    config_path: Optional[Union[str, Path]] = None, quiet: bool = False
) -> None:
    config, resolved_config_path = load_config(config_path)
    db_path = resolve_db_path(config, resolved_config_path)
    
    # Ensure parent directory of database exists
    db_path.parent.mkdir(parents=True, exist_ok=True)
    
    if not quiet:
        print(f"Initializing database at {db_path.absolute()}...")
    schema = """
    CREATE TABLE IF NOT EXISTS event_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
        type TEXT NOT NULL,
        tags TEXT,
        payload TEXT NOT NULL,
        fingerprint TEXT,
        source_id TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_log_timestamp ON event_log(timestamp);
    CREATE INDEX IF NOT EXISTS idx_log_type ON event_log(type);

    CREATE TABLE IF NOT EXISTS unprocessed_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
        payload TEXT NOT NULL,
        failure_reason TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_unprocessed_timestamp ON unprocessed_events(timestamp);
    """
    with get_connection(config_path=config_path) as conn:
        conn.executescript(schema)
        existing_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(event_log);")
        }
        if "fingerprint" not in existing_columns:
            conn.execute("ALTER TABLE event_log ADD COLUMN fingerprint TEXT;")
        if "source_id" not in existing_columns:
            conn.execute("ALTER TABLE event_log ADD COLUMN source_id TEXT;")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_log_fingerprint ON event_log(fingerprint);"
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_log_source_id ON event_log(source_id);")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_log_source_id_timestamp_id "
            "ON event_log(source_id, timestamp DESC, id DESC);"
        )
        if sqlite3.sqlite_version_info < (3, 25, 0):
            raise RuntimeError(
                f"SQLite {sqlite3.sqlite_version} does not support window functions required for event_log_latest_by_source; "
                "please upgrade to SQLite >= 3.25.0."
            )
        conn.execute("DROP VIEW IF EXISTS event_log_latest_by_source;")
        conn.execute(
            """
            CREATE VIEW event_log_latest_by_source AS
            SELECT id, timestamp, type, tags, payload, fingerprint, source_id
            FROM (
                SELECT *,
                    ROW_NUMBER() OVER (
                        PARTITION BY source_id
                        ORDER BY timestamp DESC, id DESC
                    ) AS rn
                FROM event_log
                WHERE source_id IS NOT NULL
            )
            WHERE rn = 1;
            """
        )
        conn.commit()
    if not quiet:
        print("Schema initialized successfully.")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Initialize the assistant memory SQLite database.")
    parser.add_argument(
        "--config",
        dest="config_path",
        help=(
            "Path to config JSON. Optional. If omitted, reads from env var "
            f"{CONFIG_PATH_ENV_VAR}, then defaults to {DEFAULT_CONFIG_PATH}."
        ),
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    initialize_database(config_path=args.config_path)
