import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# Add scripts directory to import path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import db_init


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


class DatabaseInitTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = Path(tempfile.mkdtemp(prefix="agent_memory_test_"))
        self.config_path, self.db_path = create_temp_config(self.temp_dir)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_initialize_database_is_idempotent(self):
        db_init.initialize_database(config_path=self.config_path)
        db_init.initialize_database(config_path=self.config_path)

        with db_init.get_connection(config_path=self.config_path) as conn:
            tables = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='event_log'"
            ).fetchall()
            indexes = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_log_type'"
            ).fetchall()

        self.assertEqual(len(tables), 1)
        self.assertEqual(len(indexes), 1)

    def test_schema_includes_fingerprint_and_source_id(self):
        db_init.initialize_database(config_path=self.config_path)

        with db_init.get_connection(config_path=self.config_path) as conn:
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(event_log);")}
            source_id_index = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_log_source_id'"
            ).fetchall()

        self.assertIn("fingerprint", columns)
        self.assertIn("source_id", columns)
        self.assertEqual(len(source_id_index), 1)

    def test_fingerprint_uniqueness_is_enforced(self):
        db_init.initialize_database(config_path=self.config_path)

        with db_init.get_connection(config_path=self.config_path) as conn:
            conn.execute(
                "INSERT INTO event_log (type, payload, fingerprint) VALUES (?, ?, ?)",
                ("system", json.dumps({}), "duplicate-fingerprint"),
            )
            conn.commit()

            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO event_log (type, payload, fingerprint) VALUES (?, ?, ?)",
                    ("system", json.dumps({}), "duplicate-fingerprint"),
                )

    def test_source_id_is_queryable(self):
        db_init.initialize_database(config_path=self.config_path)

        with db_init.get_connection(config_path=self.config_path) as conn:
            conn.execute(
                "INSERT INTO event_log (type, payload, source_id) VALUES (?, ?, ?)",
                ("system", json.dumps({}), "task-card-123"),
            )
            conn.commit()

            rows = conn.execute(
                "SELECT id FROM event_log WHERE source_id = 'task-card-123'"
            ).fetchall()

        self.assertEqual(len(rows), 1)

    def test_migration_adds_columns_to_existing_table(self):
        with db_init.get_connection(config_path=self.config_path) as conn:
            conn.executescript(
                """
                CREATE TABLE event_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                    type TEXT NOT NULL,
                    tags TEXT,
                    payload TEXT NOT NULL
                );
                """
            )
            conn.commit()

        db_init.initialize_database(config_path=self.config_path)

        with db_init.get_connection(config_path=self.config_path) as conn:
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(event_log);")}
            indexes = {
                row["name"]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index';")
            }

            conn.execute(
                "INSERT INTO event_log (type, payload, fingerprint) VALUES (?, ?, ?)",
                ("system", json.dumps({}), "duplicate-fingerprint"),
            )
            conn.commit()

            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO event_log (type, payload, fingerprint) VALUES (?, ?, ?)",
                    ("system", json.dumps({}), "duplicate-fingerprint"),
                )

        self.assertIn("fingerprint", columns)
        self.assertIn("source_id", columns)
        self.assertIn("idx_log_fingerprint", indexes)
        self.assertIn("idx_log_source_id", indexes)

    def test_latest_by_source_view_returns_most_recent_row_per_source(self):
        db_init.initialize_database(config_path=self.config_path)

        with db_init.get_connection(config_path=self.config_path) as conn:
            conn.execute(
                "INSERT INTO event_log (type, payload, source_id, timestamp) VALUES (?, ?, ?, ?)",
                ("system", json.dumps({"state": "todo"}), "task-card-123", "2026-01-01 00:00:00"),
            )
            conn.execute(
                "INSERT INTO event_log (type, payload, source_id, timestamp) VALUES (?, ?, ?, ?)",
                ("system", json.dumps({"state": "doing"}), "task-card-123", "2026-01-02 00:00:00"),
            )
            conn.execute(
                "INSERT INTO event_log (type, payload, source_id, timestamp) VALUES (?, ?, ?, ?)",
                ("system", json.dumps({"state": "done"}), "task-card-123", "2026-01-03 00:00:00"),
            )
            # Same timestamp as above; should win due to higher id.
            conn.execute(
                "INSERT INTO event_log (type, payload, source_id, timestamp) VALUES (?, ?, ?, ?)",
                ("system", json.dumps({"state": "done_2"}), "task-card-123", "2026-01-03 00:00:00"),
            )
            conn.execute(
                "INSERT INTO event_log (type, payload, source_id, timestamp) VALUES (?, ?, ?, ?)",
                ("system", json.dumps({"state": "open"}), "task-card-456", "2026-01-01 00:00:00"),
            )
            conn.commit()

            rows = conn.execute(
                "SELECT source_id, payload FROM event_log_latest_by_source ORDER BY source_id"
            ).fetchall()
            history_rows = conn.execute(
                "SELECT id FROM event_log WHERE source_id = 'task-card-123'"
            ).fetchall()

        self.assertEqual(len(rows), 2)
        self.assertEqual(json.loads(rows[0]["payload"])["state"], "done_2")
        self.assertEqual(rows[0]["source_id"], "task-card-123")
        self.assertEqual(json.loads(rows[1]["payload"])["state"], "open")
        self.assertEqual(rows[1]["source_id"], "task-card-456")
        # full history is preserved in the base table
        self.assertEqual(len(history_rows), 4)

    def test_latest_by_source_view_excludes_null_source_id(self):
        db_init.initialize_database(config_path=self.config_path)

        with db_init.get_connection(config_path=self.config_path) as conn:
            conn.execute(
                "INSERT INTO event_log (type, payload) VALUES (?, ?)",
                ("system", json.dumps({})),
            )
            conn.commit()

            rows = conn.execute("SELECT * FROM event_log_latest_by_source").fetchall()

        self.assertEqual(len(rows), 0)

    def test_composite_index_matches_view_partition_and_order(self):
        db_init.initialize_database(config_path=self.config_path)

        with db_init.get_connection(config_path=self.config_path) as conn:
            indexes = {
                row["name"]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index';")
            }

        self.assertIn("idx_log_source_id_timestamp_id", indexes)

    def test_latest_by_source_view_is_recreated_idempotently(self):
        db_init.initialize_database(config_path=self.config_path)
        db_init.initialize_database(config_path=self.config_path)

        with db_init.get_connection(config_path=self.config_path) as conn:
            views = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='view' AND name='event_log_latest_by_source'"
            ).fetchall()

        self.assertEqual(len(views), 1)

    def test_insert_and_json_query(self):
        db_init.initialize_database(config_path=self.config_path)

        dummy_payload = {
            "amount": 42.50,
            "merchant": "Coffee Shop",
            "currency": "USD",
        }
        dummy_tags = ["finance", "coffee"]

        with db_init.get_connection(config_path=self.config_path) as conn:
            conn.execute(
                "INSERT INTO event_log (type, tags, payload) VALUES (?, ?, ?)",
                ("expense", json.dumps(dummy_tags), json.dumps(dummy_payload)),
            )
            conn.commit()

            rows = conn.execute(
                """
                SELECT id, timestamp, type, payload
                FROM event_log
                WHERE type = 'expense'
                  AND json_extract(payload, '$.merchant') = 'Coffee Shop'
                  AND CAST(json_extract(payload, '$.amount') AS REAL) > 10.0;
                """
            ).fetchall()

        self.assertEqual(len(rows), 1)
        payload = json.loads(rows[0]["payload"])
        self.assertEqual(payload["merchant"], "Coffee Shop")
        self.assertEqual(payload["amount"], 42.5)

    def test_default_config_when_default_memory_json_missing(self):
        fake_home = self.temp_dir / "fake_home"
        fake_home.mkdir()
        fake_default_config = fake_home / ".db" / "memory.json"
        with mock.patch.dict(os.environ, {db_init.CONFIG_PATH_ENV_VAR: ""}):
            with mock.patch.object(db_init, "DEFAULT_CONFIG_PATH", fake_default_config):
                with mock.patch("pathlib.Path.home", return_value=fake_home):
                    config, resolved_path = db_init.load_config()

        self.assertEqual(resolved_path, fake_default_config.resolve())
        self.assertEqual(Path(config["db_path"]), fake_home / ".db" / "assistant_memory.db")
        self.assertEqual(config["pragmas"], {"journal_mode": "WAL", "synchronous": "NORMAL"})

    def test_explicit_missing_config_raises_file_not_found(self):
        missing = self.temp_dir / "missing.json"
        with self.assertRaises(FileNotFoundError):
            db_init.load_config(config_path=missing)

    def test_query_guide_path_is_optional(self):
        minimal_config = self.temp_dir / "minimal.json"
        minimal_config.write_text(json.dumps({"db_path": str(self.db_path)}), encoding="utf-8")
        config, _ = db_init.load_config(config_path=minimal_config)
        self.assertEqual(config["db_path"], str(self.db_path))

    def test_get_connection_read_only_auto_initializes_missing_db(self):
        fresh_db = self.temp_dir / "nested" / "fresh_memory.db"
        fresh_config = self.temp_dir / "fresh.json"
        fresh_config.write_text(json.dumps({"db_path": str(fresh_db)}), encoding="utf-8")

        with db_init.get_connection(read_only=True, config_path=fresh_config) as conn:
            tables = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='event_log'"
            ).fetchall()
            views = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='view' AND name='event_log_latest_by_source'"
            ).fetchall()

        self.assertTrue(fresh_db.exists())
        self.assertEqual(len(tables), 1)
        self.assertEqual(len(views), 1)

    def test_default_config_respects_home_env_without_patching_constant(self):
        fake_home = self.temp_dir / "env_home"
        fake_home.mkdir()
        with mock.patch.dict(os.environ, {"HOME": str(fake_home), db_init.CONFIG_PATH_ENV_VAR: ""}):
            config, resolved_path = db_init.load_config()

        self.assertEqual(resolved_path, (fake_home / ".db" / "memory.json").resolve())
        self.assertEqual(Path(config["db_path"]), fake_home / ".db" / "assistant_memory.db")

    def test_get_connection_read_only_auto_initializes_zero_byte_db(self):
        empty_db = self.temp_dir / "empty.db"
        empty_db.touch()
        empty_config = self.temp_dir / "empty.json"
        empty_config.write_text(json.dumps({"db_path": str(empty_db)}), encoding="utf-8")

        with db_init.get_connection(read_only=True, config_path=empty_config) as conn:
            tables = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='event_log'"
            ).fetchall()

        self.assertEqual(len(tables), 1)

    def test_remote_only_config_gives_clear_error_for_local_db_commands(self):
        remote_config = self.temp_dir / "remote.json"
        remote_config.write_text(json.dumps({"api_url": "https://memory.example.ts.net"}), encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "remote mode.*api_url.*db_path"):
            db_init.load_config(config_path=remote_config)


if __name__ == "__main__":
    unittest.main()
