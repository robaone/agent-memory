import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

# Add scripts directory to import path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import db_init
import query_events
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


class QueryEventsTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = Path(tempfile.mkdtemp(prefix="agent_memory_query_test_"))
        self.config_path, self.db_path = create_temp_config(self.temp_dir)
        db_init.initialize_database(config_path=self.config_path)

        # Seed data
        record_event.record_event(
            event_type="expense",
            tags=["coffee", "personal"],
            payload={"amount": 5.5, "merchant": "Cafe", "category": "Food", "currency": "USD"},
            timestamp="2026-06-01 08:00:00",
            config_path=self.config_path,
        )
        record_event.record_event(
            event_type="expense",
            tags=["software", "work"],
            payload={"amount": 20.0, "merchant": "GitHub", "category": "Tools", "currency": "USD"},
            timestamp="2026-06-02 12:00:00",
            config_path=self.config_path,
        )
        record_event.record_event(
            event_type="journal",
            tags=["reflection"],
            payload={"content": "Great productive day.", "sentiment": "positive"},
            timestamp="2026-06-02 20:00:00",
            config_path=self.config_path,
        )

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_query_by_type(self):
        result = query_events.query_events(event_type="expense", config_path=self.config_path)
        self.assertEqual(result["count"], 2)
        self.assertTrue(all(e["type"] == "expense" for e in result["events"]))

    def test_query_by_tag(self):
        result = query_events.query_events(tags=["work"], config_path=self.config_path)
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["events"][0]["payload"]["merchant"], "GitHub")

    def test_query_by_payload_contains(self):
        result = query_events.query_events(
            payload_contains={"merchant": "Cafe"},
            config_path=self.config_path,
        )
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["events"][0]["payload"]["merchant"], "Cafe")

    def test_query_by_time_range(self):
        result = query_events.query_events(
            since="2026-06-02",
            until="2026-06-02 23:59:59",
            config_path=self.config_path,
        )
        self.assertEqual(result["count"], 2)

    def test_query_limit(self):
        result = query_events.query_events(limit=1, config_path=self.config_path)
        self.assertEqual(result["count"], 1)

    def test_query_events_on_uninitialized_db_returns_empty(self):
        fresh_dir = self.temp_dir / "fresh"
        fresh_dir.mkdir()
        fresh_config = fresh_dir / "memory.json"
        fresh_config.write_text(
            json.dumps({"db_path": str(fresh_dir / "fresh.db")}),
            encoding="utf-8",
        )
        result = query_events.query_events(config_path=fresh_config)
        self.assertEqual(result, {"count": 0, "events": []})


if __name__ == "__main__":
    unittest.main()
