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


class RecordEventTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = Path(tempfile.mkdtemp(prefix="agent_memory_record_test_"))
        self.config_path, self.db_path = create_temp_config(self.temp_dir)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_record_valid_event(self):
        payload = {
            "amount": 25.0,
            "merchant": "Bookstore",
            "category": "Education",
            "currency": "USD",
        }
        tags = ["books", "learning"]
        event_id = record_event.record_event(
            event_type="expense",
            tags=tags,
            payload=payload,
            config_path=self.config_path,
        )
        self.assertIsInstance(event_id, int)
        self.assertGreater(event_id, 0)

        with db_init.get_connection(config_path=self.config_path) as conn:
            row = conn.execute("SELECT * FROM event_log WHERE id = ?", (event_id,)).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["type"], "expense")
            self.assertEqual(json.loads(row["tags"]), tags)
            self.assertEqual(json.loads(row["payload"]), payload)

    def test_record_duplicate_event_returns_existing_id(self):
        payload = {
            "amount": 10.0,
            "merchant": "Bakery",
            "category": "Food",
            "currency": "USD",
        }
        tags = ["breakfast"]
        id1 = record_event.record_event(
            event_type="expense",
            tags=tags,
            payload=payload,
            config_path=self.config_path,
            timestamp="2026-01-01 10:00:00",
        )
        id2 = record_event.record_event(
            event_type="expense",
            tags=tags,
            payload=payload,
            config_path=self.config_path,
            timestamp="2026-01-01 10:00:00",
        )
        self.assertEqual(id1, id2)

    def test_record_event_schema_mismatch_raises_error(self):
        payload = {
            "amount": "not-a-number",
            "merchant": "Bakery",
            "category": "Food",
            "currency": "USD",
        }
        with self.assertRaises(ValueError):
            record_event.record_event(
                event_type="expense",
                tags=["food"],
                payload=payload,
                config_path=self.config_path,
            )

    def test_record_unprocessed_event_writes_to_dlq(self):
        dlq_id = record_event.record_unprocessed_event(
            payload="malformed raw text",
            failure_reason="Invalid JSON syntax",
            config_path=self.config_path,
        )
        self.assertIsInstance(dlq_id, int)
        self.assertGreater(dlq_id, 0)

        with db_init.get_connection(config_path=self.config_path) as conn:
            row = conn.execute("SELECT * FROM unprocessed_events WHERE id = ?", (dlq_id,)).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["payload"], "malformed raw text")
            self.assertEqual(row["failure_reason"], "Invalid JSON syntax")


if __name__ == "__main__":
    unittest.main()
