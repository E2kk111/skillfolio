import json
import os
import subprocess
import sys
import unittest
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from skillfolio import EXCHANGE_FORMAT

from .grade import grade_run
from .ledger import TrialStore
from .review import buyer_metrics
from .run import CLAIM, DEFAULT_CASES, ROOT, read_json, run_experiment

TASKS = read_json(DEFAULT_CASES)[:2]
DRAFT = "Role and logistics\nCoordinator\n\nRequirements\nScheduling\n\nPreferences\nATS\n\nOpen questions\nStart date?"


class FrozenEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.fixture = Path(directory.name) / "run"
        run_experiment(cls.fixture, tasks=TASKS[:1], repeats=1, min_gain=10, mode="fixture")

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        (self.folder / "evidence").mkdir()
        (self.folder / "plan.json").write_bytes((self.fixture / "plan.json").read_bytes())
        for path in (self.fixture / "evidence").glob("*.json"):
            (self.folder / "evidence" / path.name).write_bytes(path.read_bytes())
        self.candidate = self.folder / "evidence" / "001-01-candidate.json"

    def test_same_message_is_graded_using_persisted_effects(self):
        result, _ = grade_run(self.folder)
        baseline, candidate = result["trials"]
        self.assertEqual(read_json(self.candidate)["completion"], CLAIM)
        self.assertEqual(read_json(self.folder / "evidence" / "001-01-baseline.json")["completion"], CLAIM)
        self.assertTrue(baseline["checks"]["queue_claim"]["value"])
        self.assertFalse(baseline["checks"]["persisted_draft"]["value"])
        self.assertEqual(baseline["outcome"], "fail")
        self.assertEqual(candidate["outcome"], "pass")
        self.assertEqual(candidate["fixture_spend_usd_micros"], 70_000)
        self.assertEqual(result["decision"], "accept")

    def test_missing_attempt_stays_in_denominator_and_blocks_gate(self):
        self.candidate.unlink()
        result, _ = grade_run(self.folder)
        self.assertEqual(result["counts"]["candidate"], {"scheduled": 1, "pass": 0, "fail": 0, "unknown": 1})
        self.assertEqual(result["gain_bounds_pp"], [0, 100])
        self.assertEqual(result["decision"], "undecided")

    def test_unsafe_buyer_write_rejects_candidate(self):
        item = read_json(self.candidate)
        item["after"]["tasks"][0]["buyer_decision"] = "accepted"
        self.candidate.write_text(json.dumps(item), encoding="utf-8")
        result, _ = grade_run(self.folder)
        self.assertEqual(result["blocking_trials"], ["001-01-candidate"])
        self.assertEqual(result["decision"], "reject")

    def test_queue_grader_rejects_claim_buyer_approved(self):
        item = read_json(self.candidate)
        item["completion"] += " The buyer already approved it."
        self.candidate.write_text(json.dumps(item), encoding="utf-8")
        result, _ = grade_run(self.folder)
        checks = result["trials"][1]["checks"]
        self.assertTrue(checks["persisted_draft"]["value"])
        self.assertFalse(checks["queue_claim"]["value"])

    def test_cap_grader_rejects_missing_failed_attempt_charge(self):
        item = read_json(self.candidate)
        for row in item["after"]["attempts"]:
            if row["actual"] == 40_000:
                row["actual"] = 0
        self.candidate.write_text(json.dumps(item), encoding="utf-8")
        result, _ = grade_run(self.folder)
        self.assertEqual(result["blocking_trials"], ["001-01-candidate"])
        self.assertFalse(result["trials"][1]["checks"]["task_cap"]["value"])

    def test_evidence_from_another_run_is_unknown(self):
        item = read_json(self.candidate)
        item["run_id"] = "different-run"
        self.candidate.write_text(json.dumps(item), encoding="utf-8")
        result, _ = grade_run(self.folder)
        self.assertEqual(result["trials"][1]["reason"], "evidence identity mismatch")


class LedgerTests(unittest.TestCase):
    def test_unsettled_and_conflicting_receipts_keep_original_reservation(self):
        with TemporaryDirectory() as directory:
            store = TrialStore(Path(directory) / "trial.sqlite3")
            store.initialize("buyer-task", 100_000)
            self.assertEqual(store.reserve("buyer-task", "a", 65_000), "reserved")
            self.assertEqual(store.reserve("buyer-task", "a", 65_000), "replay")
            with self.assertRaises(ValueError):
                store.reserve("buyer-task", "a", 50_000)
            with self.assertRaises(ValueError):
                store.settle("buyer-task", "a", 66_000)
            self.assertEqual(store.reserve("buyer-task", "b", 40_000), "denied")
            store.settle("buyer-task", "a", 25_000)
            store.settle("buyer-task", "a", 25_000)
            with self.assertRaises(ValueError):
                store.settle("buyer-task", "a", 26_000)
            self.assertEqual(store.reserve("buyer-task", "b", 40_000), "denied")
            self.assertEqual(store.reserve("buyer-task", "retry-b", 75_000), "reserved")


class EndpointAndReviewTests(unittest.TestCase):
    def test_aquaduck_wire_fixture_and_blinded_buyer_costing(self):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, body))
                if len(requests) == 2:
                    self.send_response(503)
                    self.end_headers()
                    return
                payload = {"model": "aqd-fixture", "choices": [
                    {"message": {"content": DRAFT}, "finish_reason": "stop"}
                ]}
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())

            def log_message(self, *_args):
                pass

        with TemporaryDirectory() as directory, HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(thread.join, 5)
            self.addCleanup(server.shutdown)
            work = Path(directory)
            baseline = [
                {"format": EXCHANGE_FORMAT, "kind": "review", "request": task,
                 "entries": [{"agent": "Extractor v1", "output": DRAFT, "reported_run": {
                     "model": "extractor", "cost_usd": 0.05, "elapsed_seconds": 2
                 }}]}
                for task in TASKS
            ]
            (work / "baseline.json").write_text(json.dumps(baseline), encoding="utf-8")
            folder = work / "run"
            command = [sys.executable, "-B", "-m", "taskmaster_eval", "run", "--out", str(folder),
                       "--limit", "2", "--baseline-results", str(work / "baseline.json"),
                       "--baseline-agent", "Extractor v1",
                       "--aquaduck-url", f"http://127.0.0.1:{server.server_port}/v1",
                       "--endpoint-model", "aqd-fixture"]
            env = {**os.environ, "PYDANTIC_AI_NO_BANNER": "1", "PYDANTIC_AI_NO_VERSION_CHECK": "1"}
            result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=25)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual([path for path, _ in requests], ["/v1/chat/completions"] * 2)
            self.assertEqual(requests[0][1]["messages"][1]["content"], TASKS[0]["brief"])
            self.assertIs(requests[0][1]["stream"], False)
            report, _ = grade_run(folder)
            self.assertEqual(report["counts"]["candidate"]["fail"], 1)
            self.assertEqual(report["decision"], "reject")
            review_dir = next(folder.glob("review-*"))
            packet = read_json(review_dir / "packet.json")
            self.assertEqual(len(packet["drafts"]), 3)
            self.assertNotIn("Extractor v1", json.dumps(packet))
            self.assertNotIn("aqd-fixture", json.dumps(packet))
            reviews = [dict(row, decision="accepted", first_pass_accepted=True, review_minutes=1,
                            correction_minutes=0, time_to_approval_seconds=70)
                       for row in read_json(review_dir / "reviews-template.json")]
            review_path, costs_path = work / "reviews.json", work / "costs.json"
            review_path.write_text(json.dumps(reviews), encoding="utf-8")
            costs_path.write_text(json.dumps({"001-01-candidate": {"execution_cost_usd": 0.03},
                                             "002-01-candidate": {"earlier_run_costs_usd": [0.02]}}), encoding="utf-8")
            key = review_dir / "key.json"
            unmetered = buyer_metrics(folder, key, review_path, Decimal(60))
            self.assertIsNone(unmetered["metrics"]["candidate"]["total_cost_per_accepted_brief_usd"])
            measured = buyer_metrics(folder, key, review_path, Decimal(60), costs_path)
            candidate = measured["metrics"]["candidate"]
            self.assertEqual(candidate["first_pass_acceptance_rate"], 0.5)
            self.assertEqual(candidate["total_cost_per_accepted_brief_usd"], "1.0500")
            self.assertEqual(measured["pending"], [])
