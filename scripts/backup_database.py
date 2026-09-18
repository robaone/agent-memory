import argparse
import datetime
import re
import sqlite3
import sys
from pathlib import Path
from typing import Optional, Union

# Ensure the local script directory is in the import search path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import db_init


def backup_database(
    config_path: Optional[Union[str, Path]] = None,
    backup_dir: Optional[Union[str, Path]] = None,
    retention_days: int = 7,
    dry_run: bool = True,
) -> Path:
    """
    Safely backs up the SQLite database to a timestamped file in the backup directory
    and cleans up old backups according to the retention policy.
    """
    if retention_days < 0:
        raise ValueError("retention_days must be a non-negative integer.")

    config, resolved_config_path = db_init.load_config(config_path)
    db_path = db_init.resolve_db_path(config, resolved_config_path)

    if not db_path.exists():
        raise FileNotFoundError(f"Database file not found: {db_path}")

    # Determine backup directory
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
        # Default to a "backups" folder adjacent to the config file (i.e. ~/.db/backups)
        resolved_backup_dir = resolved_config_path.parent / "backups"

    print(f"Source DB: {db_path}")
    print(f"Backup Dir: {resolved_backup_dir}")
    print(f"Retention: {retention_days} days")
    print(f"Dry Run: {dry_run}")

    # Ensure backup directory exists if we're not doing a dry run
    if not dry_run:
        resolved_backup_dir.mkdir(parents=True, exist_ok=True)

    # Generate backup filename
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_filename = f"assistant_memory_backup_{timestamp}.db"
    backup_path = resolved_backup_dir / backup_filename

    # Perform SQLite online backup
    if dry_run:
        print(f"[DRY RUN] Would back up database to: {backup_path}")
    else:
        print(f"Backing up database to: {backup_path}...")
        # Open source database in read-only mode to prevent lock escalations
        src_uri = f"file:{db_path.absolute()}?mode=ro"
        src_conn = sqlite3.connect(src_uri, uri=True)
        dest_conn = sqlite3.connect(backup_path)
        try:
            with dest_conn:
                src_conn.backup(dest_conn)
        finally:
            dest_conn.close()
            src_conn.close()
        print("Backup completed successfully.")

    # Cleanup old backups based on retention policy
    clean_old_backups(resolved_backup_dir, retention_days, dry_run)

    return backup_path


def clean_old_backups(backup_dir: Path, retention_days: int, dry_run: bool) -> None:
    if not backup_dir.exists():
        return

    filename_pattern = re.compile(r"^assistant_memory_backup_(\d{8})_(\d{6})\.db$")
    now = datetime.datetime.now()
    threshold = datetime.timedelta(days=retention_days)

    for item in backup_dir.iterdir():
        if not item.is_file():
            continue

        match = filename_pattern.match(item.name)
        if not match:
            continue

        try:
            file_time = datetime.datetime.strptime(match.group(1) + match.group(2), "%Y%m%d%H%M%S")
        except ValueError:
            continue

        if now - file_time > threshold:
            if dry_run:
                print(f"[DRY RUN] Would delete expired backup: {item}")
            else:
                print(f"Deleting expired backup: {item}...")
                item.unlink()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Safely back up the assistant memory SQLite database and manage retention."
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
        help="Directory to store backups. Defaults to 'backups' subdirectory next to config file.",
    )
    parser.add_argument(
        "--retention-days",
        type=int,
        default=7,
        help="Number of days to retain backup files. Defaults to 7.",
    )
    parser.add_argument(
        "--no-dry-run",
        action="store_false",
        dest="dry_run",
        default=True,
        help="Actually execute the backup and cleanup (default is dry-run).",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    try:
        backup_database(
            config_path=args.config_path,
            backup_dir=args.backup_dir,
            retention_days=args.retention_days,
            dry_run=args.dry_run,
        )
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
