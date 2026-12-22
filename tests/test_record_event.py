import json
import os
import shutil
import subprocess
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

    def test_record_event_rejects_invalid_timestamp(self):
        with self.assertRaisesRegex(ValueError, "timestamp must be in"):
            record_event.record_event(
                event_type="context_note",
                tags=["note"],
                payload={"content": "hello"},
                timestamp="2026-09-28T09:15:00Z",
                config_path=self.config_path,
            )

    def test_record_event_rejects_empty_or_whitespace_tags(self):
        for bad_tags in ([""], ["valid", "   "]):
            with self.assertRaisesRegex(ValueError, "tags"):
                record_event.record_event(
                    event_type="context_note",
                    tags=bad_tags,
                    payload={"content": "hello"},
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

    def test_zero_config_cli_works_from_external_cwd(self):
        scripts_dir = Path(__file__).resolve().parent.parent / "scripts"
        fake_home = self.temp_dir / "zero_config_home"
        external_cwd = self.temp_dir / "workspace"
        fake_home.mkdir()
        external_cwd.mkdir()

        env = {k: v for k, v in os.environ.items() if k not in ("MEMORY_DB_CONFIG_PATH", "AGENT_MEMORY_API_URL")}
        env["HOME"] = str(fake_home)

        query_before = subprocess.run(
            [sys.executable, str(scripts_dir / "query_events.py")],
            cwd=external_cwd,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(query_before.returncode, 0, query_before.stderr)
        self.assertEqual(json.loads(query_before.stdout), {"count": 0, "events": []})

        record = subprocess.run(
            [
                sys.executable,
                str(scripts_dir / "record_event.py"),
                "--type", "context_note",
                "--tags", '["setup"]',
                "--payload", '{"content": "Works with zero config"}',
            ],
            cwd=external_cwd,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(record.returncode, 0, record.stderr)
        self.assertEqual(json.loads(record.stdout), {"status": "ok", "event_id": 1})

        sql_res = subprocess.run(
            [
                sys.executable,
                str(scripts_dir / "query_database.py"),
                "--sql", "SELECT id, type FROM event_log",
            ],
            cwd=external_cwd,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(sql_res.returncode, 0, sql_res.stderr)
        self.assertEqual(json.loads(sql_res.stdout), {"count": 1, "rows": [{"id": 1, "type": "context_note"}]})
        self.assertTrue((fake_home / ".db" / "assistant_memory.db").exists())


if __name__ == "__main__":
    unittest.main()
