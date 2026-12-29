import json
import os
import subprocess
import sys
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

from sie_runner import SIEClient
from skillfolio import read_json, validate_result

ROOT = Path(__file__).resolve().parents[1]
TASK_FILE = ROOT / "skills" / "recruiter-intake-brief" / "examples" / "task.json"
COHORT_FILE = ROOT / "pilots" / "recruiter-intake" / "cases.json"
MODEL = "Qwen/Qwen3.5-4B"
DRAFT = "Role and logistics\nDraft for recruiter review\n\nOpen questions\nConfirm the start date."


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append((self.path, self.headers.get("Authorization"), request))
        if len(self.server.requests) == self.server.fail_at:
            self.send_response(503)
            self.end_headers()
            self.wfile.write(b"private fixture response")
            return
        response = {
            "model": MODEL,
            "choices": [{
                "finish_reason": self.server.finish_reason,
                "message": {"content": DRAFT},
            }],
        }
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(response).encode())

    def log_message(self, *args):
        pass


class SIERunnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Handler)
        cls.addClassCleanup(cls.server.server_close)
        cls.thread = Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.addClassCleanup(cls.server.shutdown)
        cls.url = f"http://127.0.0.1:{cls.server.server_port}/v1"

    def setUp(self):
        self.server.requests = []
        self.server.fail_at = None
        self.server.finish_reason = "stop"

    def invoke(self, task_file, *options):
        return subprocess.run(
            [sys.executable, "-B", "skillfolio.py", "run-sie", str(task_file),
             "--base-url", self.url, *options],
            cwd=ROOT,
            env={**os.environ, "SIE_API_KEY": "test-sie-key"},
            text=True,
            capture_output=True,
            timeout=15,
        )

    def test_task_result_preserves_exchange_fields_and_model_revision(self):
        task = read_json(TASK_FILE)
        response = self.invoke(TASK_FILE, "--model-revision", "fixture-1")
        self.assertEqual(response.returncode, 0, response.stderr)
        result = json.loads(response.stdout)
        validate_result(task, result)
        self.assertEqual(result["model"], MODEL + "@fixture-1")
        self.assertEqual(result["output"], DRAFT)
        self.assertIsNone(result["cost_usd"])
        self.assertGreaterEqual(result["elapsed_seconds"], 0)
        endpoint, bearer, request = self.server.requests[0]
        self.assertEqual(endpoint, "/v1/chat/completions")
        self.assertEqual(bearer, "Bearer test-sie-key")
        self.assertEqual(request["model"], MODEL)
        self.assertIn("Buyer acceptance criteria", request["messages"][0]["content"])
        self.assertEqual(request["messages"][1], {"role": "user", "content": task["brief"]})

    def test_all_ten_cohort_results_validate_against_their_task(self):
        response = self.invoke(COHORT_FILE)
        self.assertEqual(response.returncode, 0, response.stderr)
        tasks = read_json(COHORT_FILE)
        attempts = json.loads(response.stdout)
        self.assertEqual(len(tasks), 10)
        self.assertEqual(len(attempts), 10)
        for task, attempt in zip(tasks, attempts):
            self.assertIsNone(attempt["error"])
            validate_result(task, attempt["result"])

    def test_preserves_cohort_records_when_one_request_fails(self):
        self.server.fail_at = 2
        response = self.invoke(COHORT_FILE)
        self.assertEqual(response.returncode, 1)
        attempts = json.loads(response.stdout)
        self.assertEqual(len(self.server.requests), 10)
        self.assertEqual([attempt["task_id"] for attempt in attempts],
                         [task["task_id"] for task in read_json(COHORT_FILE)])
        self.assertIsNone(attempts[1]["result"])
        self.assertEqual(attempts[1]["error"], "SIE returned HTTP 503")
        self.assertIsNotNone(attempts[2]["result"])
        self.assertNotIn("private fixture response", response.stdout + response.stderr)

    def test_rejects_an_incomplete_draft(self):
        self.server.finish_reason = "length"
        response = self.invoke(TASK_FILE)
        self.assertEqual(response.returncode, 1)
        self.assertEqual(response.stdout, "")
        self.assertIn("did not finish", response.stderr)

    def test_requires_https_for_a_remote_bearer_token(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            SIEClient("http://example.test", timeout=30, api_key="fixture")

    def test_rejects_a_malformed_key_without_echoing_it(self):
        key = "fixture\nsecret"
        with self.assertRaisesRegex(ValueError, "^SIE_API_KEY must contain a single token$"):
            SIEClient(self.url, timeout=30, api_key=key)


if __name__ == "__main__":
    unittest.main()
