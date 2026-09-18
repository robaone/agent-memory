import argparse
import sys
from pathlib import Path
from typing import Optional, Union

# Ensure the local script directory is in the import search path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import db_init
import pubsub_ingest


def list_dlq(config_path: Optional[Union[str, Path]] = None, limit: int = 100):
    """
    Lists unprocessed events in the DLQ with ID, timestamp, failure reason, and a payload preview.
    """
    db_init.initialize_database(config_path=config_path)
    with db_init.get_connection(config_path=config_path, read_only=True) as conn:
        rows = conn.execute(
            "SELECT id, timestamp, failure_reason, payload FROM unprocessed_events ORDER BY timestamp DESC LIMIT ?",
            (limit,),
        ).fetchall()

        if not rows:
            print("Dead-letter queue is empty.")
            return

        print(f"{'ID':<6} | {'Timestamp':<19} | {'Failure Reason':<40} | Payload Preview")
        print("-" * 100)
        for row in rows:
            reason = row["failure_reason"]
            if len(reason) > 40:
                reason = reason[:37] + "..."
            payload = row["payload"]
            payload_preview = payload.replace("\n", " ")
            if len(payload_preview) > 40:
                payload_preview = payload_preview[:37] + "..."
            print(f"{row['id']:<6} | {row['timestamp']:<19} | {reason:<40} | {payload_preview}")


def show_dlq_event(event_id: int, config_path: Optional[Union[str, Path]] = None):
    """
    Shows details of a specific DLQ event.
    """
    db_init.initialize_database(config_path=config_path)
    with db_init.get_connection(config_path=config_path, read_only=True) as conn:
        row = conn.execute(
            "SELECT id, timestamp, failure_reason, payload FROM unprocessed_events WHERE id = ?",
            (event_id,),
        ).fetchone()

        if not row:
            print(f"Error: DLQ event with ID {event_id} not found.", file=sys.stderr)
            sys.exit(1)

        print(f"=== DLQ Event {row['id']} ===")
        print(f"Timestamp:      {row['timestamp']}")
        print(f"Failure Reason: {row['failure_reason']}")
        print("Raw Payload:")
        print("-" * 40)
        print(row["payload"])
        print("-" * 40)


def replay_dlq_event(
    event_id: int,
    config_path: Optional[Union[str, Path]] = None,
    dry_run: bool = True,
    llm_enabled: bool = True,
    llm_model: str = "llama3.1:8b",
    llm_url: str = "http://localhost:11434/api/generate",
) -> bool:
    """
    Attempts to replay a DLQ event. If successful and not a dry-run, deletes it from DLQ.
    """
    db_init.initialize_database(config_path=config_path)
    with db_init.get_connection(config_path=config_path, read_only=True) as conn:
        row = conn.execute(
            "SELECT id, timestamp, failure_reason, payload FROM unprocessed_events WHERE id = ?",
            (event_id,),
        ).fetchone()

        if not row:
            print(f"Error: DLQ event with ID {event_id} not found.", file=sys.stderr)
            return False

        payload_str = row["payload"]
        print(f"Replaying DLQ event {event_id} (Reason: {row['failure_reason']})...")

        try:
            event_id_success = pubsub_ingest.ingest_single_payload(
                data_str=payload_str,
                config_path=config_path,
                dry_run=dry_run,
                llm_enabled=llm_enabled,
                llm_model=llm_model,
                llm_url=llm_url,
            )
            if dry_run:
                print(f"[DRY RUN] Would successfully ingest event. Replay successful.")
                return True
            else:
                print(f"Successfully replayed and ingested event as log entry {event_id_success}.")
                # Remove from DLQ
                delete_dlq_event(event_id, config_path=config_path, dry_run=False)
                return True
        except Exception as err:
            print(f"Replay failed for DLQ event {event_id}: {err}", file=sys.stderr)
            return False


def delete_dlq_event(event_id: int, config_path: Optional[Union[str, Path]] = None, dry_run: bool = True):
    """
    Deletes a DLQ event.
    """
    if dry_run:
        print(f"[DRY RUN] Would delete DLQ event {event_id}.")
        return

    db_init.initialize_database(config_path=config_path)
    with db_init.get_connection(config_path=config_path) as conn:
        conn.execute("DELETE FROM unprocessed_events WHERE id = ?", (event_id,))
        conn.commit()
        print(f"Deleted DLQ event {event_id}.")


def clear_dlq(config_path: Optional[Union[str, Path]] = None, dry_run: bool = True):
    """
    Clears all DLQ events.
    """
    if dry_run:
        print("[DRY RUN] Would clear all DLQ events.")
        return

    db_init.initialize_database(config_path=config_path)
    with db_init.get_connection(config_path=config_path) as conn:
        cursor = conn.execute("DELETE FROM unprocessed_events")
        count = cursor.rowcount
        conn.commit()
        print(f"Cleared {count} event(s) from the dead-letter queue.")


def replay_all(
    config_path: Optional[Union[str, Path]] = None,
    dry_run: bool = True,
    llm_enabled: bool = True,
    llm_model: str = "llama3.1:8b",
    llm_url: str = "http://localhost:11434/api/generate",
):
    """
    Replays all failed events currently in the DLQ.
    """
    db_init.initialize_database(config_path=config_path)
    with db_init.get_connection(config_path=config_path, read_only=True) as conn:
        rows = conn.execute("SELECT id FROM unprocessed_events ORDER BY id").fetchall()
        event_ids = [row["id"] for row in rows]

    if not event_ids:
        print("Dead-letter queue is empty.")
        return

    total = len(event_ids)
    print(f"Found {total} event(s) in dead-letter queue to replay.")
    success_count = 0

    for event_id in event_ids:
        if replay_dlq_event(
            event_id=event_id,
            config_path=config_path,
            dry_run=dry_run,
            llm_enabled=llm_enabled,
            llm_model=llm_model,
            llm_url=llm_url,
        ):
            success_count += 1

        print("-" * 40)
        action = "Would reprocess" if dry_run else "Reprocessed"
        print(f"{action} {success_count}/{total} event(s) successfully.")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Dead-letter queue (DLQ) operator CLI for listing, showing, and replaying unprocessable events."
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
        "--list",
        action="store_true",
        help="List events in DLQ (default action).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Limit number of listed events (default 100).",
    )
    parser.add_argument(
        "--show",
        type=int,
        metavar="ID",
        help="Show full details of a DLQ event by its ID.",
    )
    parser.add_argument(
        "--replay",
        type=int,
        metavar="ID",
        help="Replay a DLQ event by its ID. Deletes the event on success.",
    )
    parser.add_argument(
        "--replay-all",
        action="store_true",
        help="Replay all DLQ events. Deletes successful events on success.",
    )
    parser.add_argument(
        "--delete",
        type=int,
        metavar="ID",
        help="Delete a DLQ event by its ID.",
    )
    parser.add_argument(
        "--clear",
        action="store_true",
        help="Delete all events from the DLQ.",
    )
    parser.add_argument(
        "--no-dry-run",
        action="store_false",
        dest="dry_run",
        default=True,
        help="Execute database writes, deletion, and replays instead of simulation.",
    )
    parser.add_argument(
        "--no-llm",
        action="store_true",
        dest="no_llm",
        default=False,
        help="Disable passing unstructured/non-conforming events to local LLM during replay.",
    )
    parser.add_argument(
        "--llm-model",
        dest="llm_model",
        help="Local LLM model name (e.g. 'llama3.1:8b') to override default configuration.",
    )
    return parser.parse_args()


def main():
    args = parse_args()

    # Load settings for defaults
    try:
        settings = pubsub_ingest.load_pubsub_config(args.config_path)
    except Exception:
        settings = {}

    llm_enabled = not args.no_llm if "llm_enabled" not in settings else (settings["llm_enabled"] and not args.no_llm)
    llm_model = args.llm_model if args.llm_model else settings.get("llm_model", "llama3.1:8b")
    llm_url = settings.get("llm_url", "http://localhost:11434/api/generate")

    if args.show is not None:
        show_dlq_event(args.show, config_path=args.config_path)
    elif args.replay is not None:
        replay_dlq_event(
            args.replay,
            config_path=args.config_path,
            dry_run=args.dry_run,
            llm_enabled=llm_enabled,
            llm_model=llm_model,
            llm_url=llm_url,
        )
    elif args.replay_all:
        replay_all(
            config_path=args.config_path,
            dry_run=args.dry_run,
            llm_enabled=llm_enabled,
            llm_model=llm_model,
            llm_url=llm_url,
        )
    elif args.delete is not None:
        delete_dlq_event(args.delete, config_path=args.config_path, dry_run=args.dry_run)
    elif args.clear:
        clear_dlq(config_path=args.config_path, dry_run=args.dry_run)
    else:
        # Default to listing
        list_dlq(config_path=args.config_path, limit=args.limit)


if __name__ == "__main__":
    main()
