import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

# Add scripts directory to import path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import db_init
import query_database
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


class QueryDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = Path(tempfile.mkdtemp(prefix="agent_memory_query_db_test_"))
        self.config_path, self.db_path = create_temp_config(self.temp_dir)
        db_init.initialize_database(config_path=self.config_path)

        # Seed data
        record_event.record_event(
            event_type="expense",
            tags=["food"],
            payload={"amount": 12.0, "merchant": "Dinner Diner", "category": "Food", "currency": "USD"},
            config_path=self.config_path,
        )
        record_event.record_event(
            event_type="expense",
            tags=["food"],
            payload={"amount": 8.0, "merchant": "Lunch Cafe", "category": "Food", "currency": "USD"},
            config_path=self.config_path,
        )

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_query_database_select(self):
        res = query_database.query_database(
            sql="SELECT type, COUNT(*) as cnt FROM event_log GROUP BY type",
            config_path=self.config_path,
        )
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["rows"][0]["type"], "expense")
        self.assertEqual(res["rows"][0]["cnt"], 2)

    def test_query_database_with_params(self):
        res = query_database.query_database(
            sql="SELECT * FROM event_log WHERE type = ?",
            params=["expense"],
            config_path=self.config_path,
        )
        self.assertEqual(res["count"], 2)

    def test_query_database_rejects_mutations(self):
        disallowed = [
            "INSERT INTO event_log (type, payload) VALUES ('a', '{}')",
            "UPDATE event_log SET type = 'b'",
            "DELETE FROM event_log",
            "DROP TABLE event_log",
            "CREATE TABLE hack(id int)",
        ]
        for statement in disallowed:
            with self.assertRaises(ValueError):
                query_database.query_database(sql=statement, config_path=self.config_path)

    def test_query_database_on_uninitialized_db_returns_empty(self):
        fresh_dir = self.temp_dir / "fresh"
        fresh_dir.mkdir()
        fresh_config = fresh_dir / "memory.json"
        fresh_config.write_text(
            json.dumps({"db_path": str(fresh_dir / "fresh.db")}),
            encoding="utf-8",
        )
        result = query_database.query_database(
            sql="SELECT id, type FROM event_log",
            config_path=fresh_config,
        )
        self.assertEqual(result, {"count": 0, "rows": []})


if __name__ == "__main__":
    unittest.main()
