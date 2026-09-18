import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

# Add scripts directory to import path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import db_init
import pubsub_ingest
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
        "pubsub": {
            "project_id": "test-project",
            "subscription_id": "test-sub",
            "batch_size": 5,
            "batch_timeout_seconds": 1.0,
            "daemon_mode": False,
            "max_retries": 2,
            "retry_backoff_seconds": 0.1,
            "llm_enabled": False,
        },
    }
    config_path.write_text(json.dumps(config), encoding="utf-8")
    return config_path, db_path


class PubSubIngestTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = Path(tempfile.mkdtemp(prefix="agent_memory_pubsub_test_"))
        self.config_path, self.db_path = create_temp_config(self.temp_dir)
        db_init.initialize_database(config_path=self.config_path)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_mock_message_ack(self):
        msg = pubsub_ingest.MockMessage("msg-1", b"data", "ack-1")
        self.assertFalse(msg.acked)
        msg.ack()
        self.assertTrue(msg.acked)

    def test_extract_first_json_object(self):
        sample = 'Here is the response: {"type": "expense", "payload": {"amount": 5.0}} and some text.'
        extracted = pubsub_ingest.extract_first_json_object(sample)
        self.assertEqual(extracted, '{"type": "expense", "payload": {"amount": 5.0}}')

    def test_ingest_single_structured_payload(self):
        event = {
            "type": "expense",
            "tags": ["food"],
            "payload": {
                "amount": 14.50,
                "merchant": "Lunch Place",
                "category": "Food",
                "currency": "USD",
            },
        }
        event_id = pubsub_ingest.ingest_single_payload(
            data_str=json.dumps(event),
            config_path=self.config_path,
            dry_run=False,
            llm_enabled=False,
        )
        self.assertGreater(event_id, 0)

        with db_init.get_connection(config_path=self.config_path) as conn:
            rows = conn.execute("SELECT id, type, payload FROM event_log WHERE id = ?", (event_id,)).fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["type"], "expense")

    def test_process_batch_with_mock_client(self):
        messages = [
            pubsub_ingest.MockMessage(
                "msg-1",
                json.dumps({
                    "type": "journal",
                    "tags": ["daily"],
                    "payload": {"content": "Smooth day", "sentiment": "positive"},
                }).encode("utf-8"),
                "ack-1",
            ),
            pubsub_ingest.MockMessage(
                "msg-2",
                b"invalid-payload-that-fails-validation",
                "ack-2",
            ),
        ]
        client = pubsub_ingest.MockSubscriberClient(messages=messages)
        response = client.pull(subscription="projects/test-project/subscriptions/test-sub")

        success, poison = pubsub_ingest.process_batch(
            client=client,
            subscription_path="projects/test-project/subscriptions/test-sub",
            received_messages=list(response.received_messages),
            config_path=self.config_path,
            dry_run=False,
            llm_enabled=False,
        )

        self.assertEqual(success, 1)
        self.assertEqual(poison, 1)
        self.assertTrue(messages[0].acked)
        self.assertTrue(messages[1].acked)  # Poison pill acked to prevent queue blocking after DLQ write


if __name__ == "__main__":
    unittest.main()
