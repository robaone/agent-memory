import json
import os
import pathlib
import shutil
import sys
import tempfile
import unittest

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

try:
    import httpx  # noqa: F401
    from fastapi.testclient import TestClient
    import api_server
    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False
    TestClient = None
    api_server = None

from db_init import CONFIG_PATH_ENV_VAR, initialize_database


@unittest.skipUnless(HAS_FASTAPI, "fastapi or httpx not installed")
class ApiServerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = pathlib.Path(tempfile.mkdtemp(prefix="api_server_test_"))
        self.config_path = self.temp_dir / "memory.json"
        self.db_path = self.temp_dir / "assistant_memory_test.db"

        config = {
            "db_path": str(self.db_path),
            "pragmas": {"journal_mode": "WAL", "synchronous": "NORMAL"},
        }
        self.config_path.write_text(json.dumps(config), encoding="utf-8")

        self.orig_env = os.environ.get(CONFIG_PATH_ENV_VAR)
        os.environ[CONFIG_PATH_ENV_VAR] = str(self.config_path)

        initialize_database(config_path=self.config_path, quiet=True)
        self.client = TestClient(api_server.app)

    def tearDown(self):
        if self.orig_env is not None:
            os.environ[CONFIG_PATH_ENV_VAR] = self.orig_env
        else:
            os.environ.pop(CONFIG_PATH_ENV_VAR, None)
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_health_check(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_default_host_and_port(self):
        self.assertEqual(api_server.HOST, "127.0.0.1")
        self.assertEqual(api_server.PORT, 8741)

    def test_record_and_query_event(self):
        payload = {
            "amount": 4.50,
            "merchant": "Coffee Shop",
            "category": "food",
            "currency": "USD",
        }
        rec_res = self.client.post(
            "/record",
            json={
                "type": "expense",
                "tags": ["coffee", "work"],
                "payload": payload,
                "timestamp": "2026-09-28 09:15:00",
            },
        )
        self.assertEqual(rec_res.status_code, 200)
        rec_data = rec_res.json()
        self.assertTrue(rec_data["ok"])
        self.assertIsInstance(rec_data["id"], int)

        query_res = self.client.post(
            "/query",
            json={"type": "expense", "tags": ["coffee"]},
        )
        self.assertEqual(query_res.status_code, 200)
        query_data = query_res.json()
        self.assertEqual(query_data["count"], 1)
        event = query_data["events"][0]
        self.assertEqual(event["type"], "expense")
        self.assertEqual(event["timestamp"], "2026-09-28 09:15:00")
        self.assertEqual(event["payload"]["merchant"], "Coffee Shop")
        self.assertEqual(event["tags"], ["coffee", "work"])

    def test_record_idempotent_with_fingerprint(self):
        payload = {
            "amount": 12.00,
            "merchant": "Bookstore",
            "category": "education",
            "currency": "USD",
        }
        res1 = self.client.post(
            "/record",
            json={
                "type": "expense",
                "tags": ["books"],
                "payload": payload,
                "fingerprint": "fp-unique-12345",
            },
        )
        self.assertEqual(res1.status_code, 200)
        id1 = res1.json()["id"]

        res2 = self.client.post(
            "/record",
            json={
                "type": "expense",
                "tags": ["books"],
                "payload": payload,
                "fingerprint": "fp-unique-12345",
            },
        )
        self.assertEqual(res2.status_code, 200)
        id2 = res2.json()["id"]
        self.assertEqual(id1, id2)

    def test_record_invalid_timestamp(self):
        res = self.client.post(
            "/record",
            json={
                "type": "expense",
                "tags": ["coffee"],
                "payload": {
                    "amount": 3.00,
                    "merchant": "Cafe",
                    "category": "food",
                    "currency": "USD",
                },
                "timestamp": "2026-09-28T09:15:00Z",
            },
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("timestamp must be in", res.json()["detail"])

    def test_record_schema_validation_failure(self):
        res = self.client.post(
            "/record",
            json={
                "type": "expense",
                "payload": {"missing_required_fields": True},
            },
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("Payload schema mismatch", res.json()["detail"])

    def test_query_filter_since_until(self):
        self.client.post(
            "/record",
            json={
                "type": "journal",
                "payload": {"content": "First entry", "sentiment": "neutral"},
                "timestamp": "2026-09-01 10:00:00",
            },
        )
        self.client.post(
            "/record",
            json={
                "type": "journal",
                "payload": {"content": "Second entry", "sentiment": "positive"},
                "timestamp": "2026-09-15 10:00:00",
            },
        )

        res = self.client.post(
            "/query",
            json={"since": "2026-09-10", "until": "2026-09-20"},
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["events"][0]["payload"]["content"], "Second entry")

    def test_query_invalid_timestamp(self):
        res = self.client.post(
            "/query",
            json={"since": "invalid-since-date"},
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("since must be in", res.json()["detail"])

    def test_query_invalid_limit(self):
        res = self.client.post("/query", json={"limit": 0})
        self.assertEqual(res.status_code, 422)

    def test_sql_select_success(self):
        self.client.post(
            "/record",
            json={
                "type": "journal",
                "payload": {"content": "SQL test note", "sentiment": "neutral"},
            },
        )

        res = self.client.post(
            "/sql",
            json={
                "sql": "SELECT id, type FROM event_log WHERE type = ?",
                "params": ["journal"],
            },
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["rows"][0]["type"], "journal")

    def test_sql_disallowed_statement(self):
        res = self.client.post(
            "/sql",
            json={"sql": "DELETE FROM event_log"},
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("Only SELECT", res.json()["detail"])

    def test_sql_syntax_error(self):
        res = self.client.post(
            "/sql",
            json={"sql": "SELECT nonexistent_column FROM nonexistent_table"},
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("Query failed", res.json()["detail"])

    def test_sql_invalid_limit(self):
        res = self.client.post(
            "/sql",
            json={"sql": "SELECT 1", "limit": -5},
        )
        self.assertEqual(res.status_code, 422)

    def test_api_version_matches_package_version(self):
        self.assertEqual(api_server.app.version, "1.1.0")

    def test_record_rejects_empty_tags(self):
        res = self.client.post(
            "/record",
            json={
                "type": "context_note",
                "tags": [""],
                "payload": {"content": "hello"},
            },
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("tags", res.json()["detail"])

    def test_query_rejects_excessive_limit(self):
        res = self.client.post("/query", json={"limit": 10000})
        self.assertEqual(res.status_code, 422)

    def test_sql_rejects_excessive_limit(self):
        res = self.client.post("/sql", json={"sql": "SELECT 1", "limit": 10000})
        self.assertEqual(res.status_code, 422)

    def test_sql_rejects_oversized_sql(self):
        huge_sql = "SELECT " + "1+" * 6000 + "1"
        res = self.client.post("/sql", json={"sql": huge_sql})
        self.assertEqual(res.status_code, 422)

    def test_record_rejects_oversized_payload(self):
        res = self.client.post(
            "/record",
            json={
                "type": "context_note",
                "tags": ["big"],
                "payload": {"content": "x" * 70000},
            },
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("payload", res.json()["detail"])

    def test_500_does_not_leak_internal_error_details(self):
        from unittest import mock

        with mock.patch.object(
            api_server,
            "record_event",
            side_effect=RuntimeError("/Users/secret/private/assistant_memory.db disk error"),
        ):
            res = self.client.post(
                "/record",
                json={
                    "type": "context_note",
                    "tags": ["test"],
                    "payload": {"content": "hello"},
                },
            )
        self.assertEqual(res.status_code, 500)
        self.assertNotIn("/Users/secret", res.json()["detail"])
        self.assertEqual(res.json()["detail"], "record failed")


if __name__ == "__main__":
    unittest.main()
