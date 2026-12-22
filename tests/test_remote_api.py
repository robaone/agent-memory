import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

SCRIPTS_DIR = pathlib.Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import remote_api


class FakeMemoryApi(BaseHTTPRequestHandler):
    requests = []
    responses = {}

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        FakeMemoryApi.requests.append((self.path, body))
        status, response = FakeMemoryApi.responses.get(self.path, (404, {"detail": "Not Found"}))
        encoded = json.dumps(response).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, *args):
        pass


class RemoteApiTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), FakeMemoryApi)
        cls.api_url = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        FakeMemoryApi.requests = []
        FakeMemoryApi.responses = {}
        self.temp_dir = tempfile.TemporaryDirectory(prefix="remote_api_test_")
        self.config_path = pathlib.Path(self.temp_dir.name) / "memory.json"

    def tearDown(self):
        self.temp_dir.cleanup()

    def write_config(self, config):
        self.config_path.write_text(json.dumps(config), encoding="utf-8")


class ResolveApiUrlTests(RemoteApiTestCase):
    def test_env_var_wins_over_config(self):
        self.write_config({"api_url": "https://from-config.example"})
        with mock.patch.dict(os.environ, {remote_api.API_URL_ENV_VAR: "https://from-env.example/"}):
            self.assertEqual(remote_api.resolve_api_url(self.config_path), "https://from-env.example")

    def test_reads_api_url_from_config_without_db_path(self):
        self.write_config({"api_url": "https://from-config.example/"})
        with mock.patch.dict(os.environ, {remote_api.API_URL_ENV_VAR: ""}):
            self.assertEqual(remote_api.resolve_api_url(self.config_path), "https://from-config.example")

    def test_returns_none_for_local_config(self):
        self.write_config({"db_path": "assistant_memory.db"})
        with mock.patch.dict(os.environ, {remote_api.API_URL_ENV_VAR: ""}):
            self.assertIsNone(remote_api.resolve_api_url(self.config_path))

    def test_returns_none_when_config_missing(self):
        with mock.patch.dict(os.environ, {remote_api.API_URL_ENV_VAR: ""}):
            self.assertIsNone(remote_api.resolve_api_url(self.config_path))

    def test_rejects_non_string_api_url_in_config(self):
        self.write_config({"api_url": 123})
        with mock.patch.dict(os.environ, {remote_api.API_URL_ENV_VAR: ""}):
            with self.assertRaisesRegex(ValueError, "api_url"):
                remote_api.resolve_api_url(self.config_path)

    def test_rejects_non_http_api_url_scheme(self):
        self.write_config({"api_url": "ftp://from-config.example"})
        with mock.patch.dict(os.environ, {remote_api.API_URL_ENV_VAR: ""}):
            with self.assertRaisesRegex(ValueError, "http:// or https://"):
                remote_api.resolve_api_url(self.config_path)

        with mock.patch.dict(os.environ, {remote_api.API_URL_ENV_VAR: "file:///tmp/memory"}):
            with self.assertRaisesRegex(ValueError, "http:// or https://"):
                remote_api.resolve_api_url(self.config_path)


class PostJsonTests(RemoteApiTestCase):
    def test_returns_decoded_response(self):
        FakeMemoryApi.responses["/sql"] = (200, {"count": 1, "rows": [{"n": 3}]})
        result = remote_api.post_json(self.api_url, "/sql", {"sql": "SELECT 3 n"})
        self.assertEqual(result, {"count": 1, "rows": [{"n": 3}]})
        self.assertEqual(FakeMemoryApi.requests, [("/sql", {"sql": "SELECT 3 n"})])

    def test_client_error_raises_value_error_with_detail(self):
        FakeMemoryApi.responses["/sql"] = (400, {"detail": "Only SELECT statements are allowed"})
        with self.assertRaisesRegex(ValueError, "Only SELECT statements are allowed"):
            remote_api.post_json(self.api_url, "/sql", {"sql": "DELETE FROM event_log"})

    def test_server_error_raises_remote_api_error(self):
        FakeMemoryApi.responses["/query"] = (500, {"detail": "query failed: disk I/O error"})
        with self.assertRaisesRegex(remote_api.RemoteApiError, "HTTP 500.*disk I/O error"):
            remote_api.post_json(self.api_url, "/query", {})

    def test_unreachable_server_raises_remote_api_error(self):
        with self.assertRaisesRegex(remote_api.RemoteApiError, "Could not reach"):
            remote_api.post_json("http://127.0.0.1:1", "/query", {})

    def test_ignores_proxy_environment(self):
        FakeMemoryApi.responses["/query"] = (200, {"count": 0, "events": []})
        unreachable_proxy = "http://127.0.0.1:1"
        proxy_env = {"HTTP_PROXY": unreachable_proxy, "http_proxy": unreachable_proxy, "NO_PROXY": "", "no_proxy": ""}
        with mock.patch.dict(os.environ, proxy_env):
            self.assertEqual(remote_api.post_json(self.api_url, "/query", {}), {"count": 0, "events": []})

    def test_post_json_rejects_non_http_scheme(self):
        with self.assertRaisesRegex(ValueError, "http:// or https://"):
            remote_api.post_json("file:///etc/passwd", "/query", {})

    def test_post_json_socket_timeout_raises_remote_api_error(self):
        fake_opener = mock.MagicMock()
        fake_opener.open.side_effect = socket.timeout("timed out")
        with mock.patch.object(remote_api, "_direct_opener", return_value=fake_opener):
            with self.assertRaisesRegex(remote_api.RemoteApiError, "Could not reach"):
                remote_api.post_json(self.api_url, "/query", {})

    def test_post_json_non_json_200_raises_remote_api_error(self):
        fake_response = mock.MagicMock()
        fake_response.read.return_value = b"<html>Bad Gateway</html>"
        fake_response.__enter__.return_value = fake_response
        fake_response.__exit__.return_value = False
        fake_opener = mock.MagicMock()
        fake_opener.open.return_value = fake_response
        with mock.patch.object(remote_api, "_direct_opener", return_value=fake_opener):
            with self.assertRaisesRegex(remote_api.RemoteApiError, "Could not reach"):
                remote_api.post_json(self.api_url, "/query", {})


class CliRoutingTests(RemoteApiTestCase):
    def run_script(self, script, *args):
        env = dict(os.environ, **{remote_api.API_URL_ENV_VAR: self.api_url})
        completed = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / script), "--config", str(self.config_path), *args],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return json.loads(completed.stdout)

    def test_record_event_posts_to_record_endpoint(self):
        FakeMemoryApi.responses["/record"] = (200, {"ok": True, "id": 42})
        output = self.run_script(
            "record_event.py",
            "--type", "journal",
            "--tags", '["personal"]',
            "--payload", '{"content": "hello"}',
            "--source-id", "src-1",
        )
        self.assertEqual(output, {"status": "ok", "event_id": 42})
        self.assertEqual(
            FakeMemoryApi.requests,
            [("/record", {"type": "journal", "tags": ["personal"], "payload": {"content": "hello"}, "source_id": "src-1"})],
        )

    def test_query_events_posts_only_given_filters(self):
        events = {"count": 1, "events": [{"id": 1, "type": "journal", "tags": [], "payload": {}, "timestamp": "2026-12-21 00:00:00"}]}
        FakeMemoryApi.responses["/query"] = (200, events)
        output = self.run_script("query_events.py", "--type", "journal", "--since", "2026-12-01", "--limit", "5")
        self.assertEqual(output, events)
        self.assertEqual(FakeMemoryApi.requests, [("/query", {"type": "journal", "since": "2026-12-01", "limit": 5})])

    def test_query_database_posts_sql_and_params(self):
        rows = {"count": 1, "rows": [{"type": "journal", "n": 89}]}
        FakeMemoryApi.responses["/sql"] = (200, rows)
        output = self.run_script(
            "query_database.py",
            "--sql", "SELECT type, COUNT(*) n FROM event_log WHERE type = ? GROUP BY type",
            "--params", '["journal"]',
        )
        self.assertEqual(output, rows)
        self.assertEqual(
            FakeMemoryApi.requests,
            [("/sql", {"sql": "SELECT type, COUNT(*) n FROM event_log WHERE type = ? GROUP BY type", "params": ["journal"], "limit": 100})],
        )


if __name__ == "__main__":
    unittest.main()
