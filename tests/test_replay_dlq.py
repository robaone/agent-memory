import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

# Add scripts directory to import path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import db_init
import record_event
import replay_dlq


def create_temp_config(temp_dir: Path):
    db_path = temp_dir / "assistant_memory_test.db"
    config_path = temp_dir / "memory.json"
    config = {
        "db_path": str(db_path),
        "query_guide_path": str(temp_dir / "query_guide.md"),
        "pragmas": {
            "journal_mode": "WAL",
            "synchronous": "NORMAL",
        },
    }
    config_path.write_text(json.dumps(config), encoding="utf-8")
    return config_path, db_path


class ReplayDLQTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = Path(tempfile.mkdtemp(prefix="agent_memory_replay_test_"))
        self.config_path, self.db_path = create_temp_config(self.temp_dir)
        db_init.initialize_database(config_path=self.config_path)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_replay_valid_dlq_event(self):
        event = {
            "type": "journal",
            "tags": ["personal"],
            "payload": {"content": "Resolved issue", "sentiment": "positive"},
        }
        dlq_id = record_event.record_unprocessed_event(
            payload=json.dumps(event),
            failure_reason="Simulated prior failure",
            config_path=self.config_path,
        )

        success = replay_dlq.replay_dlq_event(
            event_id=dlq_id,
            config_path=self.config_path,
            dry_run=False,
            llm_enabled=False,
        )
        self.assertTrue(success)

        # Check that event was removed from DLQ and added to event_log
        with db_init.get_connection(config_path=self.config_path) as conn:
            dlq_rows = conn.execute("SELECT * FROM unprocessed_events WHERE id = ?", (dlq_id,)).fetchall()
            self.assertEqual(len(dlq_rows), 0)

            log_rows = conn.execute("SELECT * FROM event_log WHERE type = 'journal'").fetchall()
            self.assertEqual(len(log_rows), 1)

    def test_delete_dlq_event(self):
        dlq_id = record_event.record_unprocessed_event(
            payload="malformed",
            failure_reason="error",
            config_path=self.config_path,
        )
        replay_dlq.delete_dlq_event(event_id=dlq_id, config_path=self.config_path, dry_run=False)

        with db_init.get_connection(config_path=self.config_path) as conn:
            rows = conn.execute("SELECT * FROM unprocessed_events WHERE id = ?", (dlq_id,)).fetchall()
            self.assertEqual(len(rows), 0)


if __name__ == "__main__":
    unittest.main()
