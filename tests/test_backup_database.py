import datetime
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

# Add scripts directory to import path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import backup_database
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


class DatabaseBackupTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = Path(tempfile.mkdtemp(prefix="agent_memory_backup_test_"))
        self.config_path, self.db_path = create_temp_config(self.temp_dir)
        db_init.initialize_database(config_path=self.config_path)

        # Seed event
        with db_init.get_connection(config_path=self.config_path) as conn:
            conn.execute(
                "INSERT INTO event_log (type, payload) VALUES (?, ?)",
                ("system", json.dumps({"status": "ready"})),
            )
            conn.commit()

        self.backup_dir = self.temp_dir / "backups"

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_backup_dry_run_does_not_create_file(self):
        backup_database.backup_database(
            config_path=self.config_path,
            backup_dir=self.backup_dir,
            dry_run=True,
        )
        self.assertFalse(self.backup_dir.exists())

    def test_backup_creates_valid_sqlite_database(self):
        backup_path = backup_database.backup_database(
            config_path=self.config_path,
            backup_dir=self.backup_dir,
            dry_run=False,
        )
        self.assertTrue(backup_path.exists())

        conn = sqlite3.connect(backup_path)
        try:
            rows = conn.execute("SELECT type, payload FROM event_log").fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][0], "system")
        finally:
            conn.close()

    def test_clean_old_backups_retention(self):
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        old_time = datetime.datetime.now() - datetime.timedelta(days=10)
        old_filename = f"assistant_memory_backup_{old_time.strftime('%Y%m%d_%H%M%S')}.db"
        old_file = self.backup_dir / old_filename
        old_file.write_text("dummy", encoding="utf-8")

        new_file = self.backup_dir / f"assistant_memory_backup_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
        new_file.write_text("dummy", encoding="utf-8")

        backup_database.clean_old_backups(self.backup_dir, retention_days=7, dry_run=False)

        self.assertFalse(old_file.exists())
        self.assertTrue(new_file.exists())


if __name__ == "__main__":
    unittest.main()
