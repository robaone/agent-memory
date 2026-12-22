import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

# Add scripts directory to import path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import db_init
import restore_database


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


class DatabaseRestoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = Path(tempfile.mkdtemp(prefix="agent_memory_restore_test_"))
        self.config_path, self.db_path = create_temp_config(self.temp_dir)

        # Initialize primary database
        db_init.initialize_database(config_path=self.config_path)

        # Write initial data to the database
        with db_init.get_connection(config_path=self.config_path) as conn:
            conn.execute(
                "INSERT INTO event_log (type, payload) VALUES (?, ?)",
                ("system", json.dumps({"initial": "data"})),
            )
            conn.commit()

        # Create a valid backup of this initial state
        self.backup_dir = self.temp_dir / "backups"
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        self.backup_file = self.backup_dir / "test_initial_backup.db"

        # Copy the db to serve as the backup file
        src_conn = sqlite3.connect(self.db_path)
        dest_conn = sqlite3.connect(self.backup_file)
        try:
            with dest_conn:
                src_conn.backup(dest_conn)
        finally:
            dest_conn.close()
            src_conn.close()

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_restore_dry_run_does_not_modify_database_or_create_safety_backup(self):
        # Modify active database with some new data to check that it is NOT overwritten
        with db_init.get_connection(config_path=self.config_path) as conn:
            conn.execute(
                "INSERT INTO event_log (type, payload) VALUES (?, ?)",
                ("user", json.dumps({"new": "data"})),
            )
            conn.commit()

        # Run restore in dry-run mode
        restore_database.restore_database(
            backup_file_path=self.backup_file,
            config_path=self.config_path,
            backup_dir=self.backup_dir,
            dry_run=True,
        )

        # Verify active database still has the new data
        with db_init.get_connection(config_path=self.config_path) as conn:
            rows = conn.execute("SELECT type, payload FROM event_log ORDER BY id").fetchall()
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1][0], "user")

        # Verify NO safety backup was created in dry run
        files = [f for f in self.backup_dir.iterdir() if f.suffix == ".db"]
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0], self.backup_file)

    def test_restore_replaces_database_and_creates_safety_backup(self):
        # Modify active database with new data (to simulate state before restore)
        with db_init.get_connection(config_path=self.config_path) as conn:
            conn.execute(
                "INSERT INTO event_log (type, payload) VALUES (?, ?)",
                ("user", json.dumps({"different": "state"})),
            )
            conn.commit()

        # Run actual restore (no dry-run)
        restore_database.restore_database(
            backup_file_path=self.backup_file,
            config_path=self.config_path,
            backup_dir=self.backup_dir,
            dry_run=False,
        )

        # Verify active database has been replaced with backup contents (should only have the initial row)
        with db_init.get_connection(config_path=self.config_path) as conn:
            rows = conn.execute("SELECT type, payload FROM event_log ORDER BY id").fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][0], "system")
            self.assertEqual(json.loads(rows[0][1]), {"initial": "data"})

        # Verify that a safety backup was created in backup_dir
        files = [f for f in self.backup_dir.iterdir() if f.suffix == ".db"]
        self.assertEqual(len(files), 2)

        safety_backups = [f for f in files if "assistant_memory_before_restore" in f.name]
        self.assertEqual(len(safety_backups), 1)

        # Verify safety backup has the "different state" data
        safety_conn = sqlite3.connect(safety_backups[0])
        try:
            rows = safety_conn.execute("SELECT type, payload FROM event_log ORDER BY id").fetchall()
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1][0], "user")
            self.assertEqual(json.loads(rows[1][1]), {"different": "state"})
        finally:
            safety_conn.close()

    def test_restore_missing_backup_raises_error(self):
        missing_path = self.temp_dir / "does_not_exist.db"
        with self.assertRaises(FileNotFoundError):
            restore_database.restore_database(
                backup_file_path=missing_path,
                config_path=self.config_path,
                backup_dir=self.backup_dir,
                dry_run=True,
            )

    def test_restore_corrupt_backup_raises_error(self):
        corrupt_path = self.backup_dir / "corrupt_backup.db"
        corrupt_path.write_text("this is not a valid SQLite database file at all", encoding="utf-8")

        with self.assertRaises(ValueError):
            restore_database.restore_database(
                backup_file_path=corrupt_path,
                config_path=self.config_path,
                backup_dir=self.backup_dir,
                dry_run=True,
            )

    def test_restore_and_verify_with_symlinked_db_path(self):
        real_dir = self.temp_dir / "real_storage"
        real_dir.mkdir()
        real_db = real_dir / "real_memory.db"
        shutil.copy2(self.db_path, real_db)

        symlink_db = self.temp_dir / "linked_memory.db"
        symlink_db.symlink_to(real_db)

        symlink_config = self.temp_dir / "symlink_memory.json"
        symlink_config.write_text(
            json.dumps({"db_path": str(symlink_db)}),
            encoding="utf-8",
        )

        self.assertTrue(restore_database.verify_integrity(symlink_db))
        restored = restore_database.restore_database(
            backup_file_path=self.backup_file,
            config_path=symlink_config,
            backup_dir=self.backup_dir,
            dry_run=False,
        )
        self.assertEqual(restored, symlink_db)
        self.assertTrue(restore_database.verify_integrity(symlink_db))


if __name__ == "__main__":
    unittest.main()
