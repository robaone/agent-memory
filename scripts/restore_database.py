import argparse
import datetime
import sqlite3
import sys
from pathlib import Path
from typing import Optional, Union

# Ensure the local script directory is in the import search path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import db_init


def verify_integrity(db_path: Path) -> bool:
    """
    Checks if a database file exists, is readable, and passes SQLite integrity checks.
    """
    if not db_path.exists():
        return False
    try:
        uri = f"file:{db_path.resolve()}?mode=ro&immutable=1"
        conn = sqlite3.connect(uri, uri=True)
        try:
            cursor = conn.cursor()
            cursor.execute("PRAGMA integrity_check;")
            result = cursor.fetchone()
            return result is not None and result[0] == "ok"
        finally:
            conn.close()
    except Exception as e:
        print(f"Integrity check failed with error: {e}", file=sys.stderr)
        return False


def restore_database(
    backup_file_path: Union[str, Path],
    config_path: Optional[Union[str, Path]] = None,
    backup_dir: Optional[Union[str, Path]] = None,
    dry_run: bool = True,
) -> Path:
    """
    Safely restores the database from a backup file after verifying the backup's
    integrity and saving a pre-restore safety snapshot of the active database.
    """
    backup_path = Path(backup_file_path).expanduser().resolve()
    if not backup_path.exists():
        raise FileNotFoundError(f"Backup file not found at: {backup_path}")

    print(f"Verifying backup file integrity for: {backup_path}...")
    if not verify_integrity(backup_path):
        raise ValueError(f"Backup file at {backup_path} failed SQLite integrity check or is invalid.")
    print("Backup file integrity is OK.")

    config, resolved_config_path = db_init.load_config(config_path)
    db_path = db_init.resolve_db_path(config, resolved_config_path)

    # Determine backup directory for the safety snapshot
    if backup_dir is not None:
        resolved_backup_dir = Path(backup_dir).expanduser().resolve()
    elif "backup_dir" in config:
        config_backup_dir = config["backup_dir"]
        if not isinstance(config_backup_dir, str) or not config_backup_dir.strip():
            raise ValueError(
                f"Config key 'backup_dir' in {resolved_config_path} must be a non-empty string."
            )
        resolved_config_backup_dir = Path(config_backup_dir).expanduser()
        if not resolved_config_backup_dir.is_absolute():
            resolved_backup_dir = (resolved_config_path.parent / resolved_config_backup_dir).resolve()
        else:
            resolved_backup_dir = resolved_config_backup_dir
    else:
        resolved_backup_dir = resolved_config_path.parent / "backups"

    print(f"Target DB to Restore: {db_path}")
    print(f"Source Backup File: {backup_path}")
    print(f"Dry Run: {dry_run}")

    # Safety backup of the existing database (if it exists)
    if db_path.exists():
        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        safety_filename = f"assistant_memory_before_restore_{timestamp}.db"
        safety_path = resolved_backup_dir / safety_filename

        if dry_run:
            print(f"[DRY RUN] Would create pre-restore safety backup of active DB at: {safety_path}")
        else:
            resolved_backup_dir.mkdir(parents=True, exist_ok=True)
            print(f"Creating pre-restore safety backup of active database at: {safety_path}...")

            src_uri = f"file:{db_path.resolve()}?mode=ro"
            src_conn = sqlite3.connect(src_uri, uri=True)
            dest_conn = sqlite3.connect(str(safety_path))
            try:
                with dest_conn:
                    src_conn.backup(dest_conn)
            finally:
                dest_conn.close()
                src_conn.close()
            print("Safety backup completed successfully.")

    if dry_run:
        print(f"[DRY RUN] Would restore database {db_path} from backup file: {backup_path}")
    else:
        # Ensure parent directory of target db exists
        db_path.parent.mkdir(parents=True, exist_ok=True)

        print(f"Restoring database to {db_path}...")
        # Use SQLite online backup API to write from backup to target DB file safely
        src_conn = sqlite3.connect(str(backup_path))
        dest_conn = sqlite3.connect(str(db_path))
        try:
            with dest_conn:
                src_conn.backup(dest_conn)
        finally:
            dest_conn.close()
            src_conn.close()

        print("Restore completed. Verifying target database integrity...")
        if not verify_integrity(db_path):
            raise RuntimeError(f"Restored database at {db_path} failed integrity checks after copy!")
        print("Restored database integrity is OK. Restore process successful.")

    return db_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Safely restore the assistant memory SQLite database from a backup file."
    )
    parser.add_argument(
        "backup_file",
        help="Path to the SQLite backup file to restore.",
    )
    parser.add_argument(
        "--config",
        dest="config_path",
        help=(
            "Path to config JSON. Optional. If omitted, reads from env var "
            f"{db_init.CONFIG_PATH_ENV_VAR}, then defaults to {db_init.DEFAULT_CONFIG_PATH}."
        ),
    )
    parser.add_argument(
        "--backup-dir",
        dest="backup_dir",
        help="Directory where pre-restore safety backups are stored. Defaults to 'backups' subdirectory next to config file.",
    )
    parser.add_argument(
        "--no-dry-run",
        action="store_false",
        dest="dry_run",
        default=True,
        help="Actually execute the restore and safety backup (default is dry-run).",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    try:
        restore_database(
            backup_file_path=args.backup_file,
            config_path=args.config_path,
            backup_dir=args.backup_dir,
            dry_run=args.dry_run,
        )
    except Exception as e:
        print(f"Error during restore: {e}", file=sys.stderr)
        sys.exit(1)
