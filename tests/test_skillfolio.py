import unittest
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

from skillfolio import compare, read_json, validate_result, validate_task

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "skills" / "recruiter-intake-brief" / "examples"
PILOT = ROOT / "pilots" / "recruiter-intake"


class SkillfolioTests(unittest.TestCase):
    def setUp(self):
        self.task = read_json(EXAMPLES / "task.json")
        self.result = read_json(EXAMPLES / "result.json")
        self.reviews = read_json(PILOT / "example-reviews.json")

    def test_accepts_example_and_matches_exported_task_id(self):
        self.assertEqual(validate_result(self.task, self.result), self.result)

    def test_rejects_result_from_another_task(self):
        self.result["task_id"] = "different-task"
        with self.assertRaisesRegex(ValueError, "task ID"):
            validate_result(self.task, self.result)

    def test_rejects_negative_and_nonfinite_run_costs(self):
        for invalid in (-1, Decimal("NaN"), Decimal("Infinity"), True, "0"):
            with self.subTest(invalid=invalid):
                self.result["cost_usd"] = invalid
                with self.assertRaisesRegex(ValueError, "cost_usd"):
                    validate_result(self.task, self.result)

    def test_fixture_compares_quote_independent_cost_and_approval_time(self):
        summary = compare(self.task, self.reviews, 60)
        first = summary["Fictional configuration A"]
        second = summary["Fictional configuration B"]
        self.assertEqual(first["total_cost_per_accepted_brief_usd"], "4.0500")
        self.assertEqual(second["total_cost_per_accepted_brief_usd"], "1.0800")
        self.assertEqual(first["median_time_to_approval_seconds"], 300)
        self.assertEqual(second["median_time_to_approval_seconds"], 100)
        self.assertEqual(first["first_pass_acceptance_rate"], 0)
        self.assertEqual(second["first_pass_acceptance_rate"], 1)

    def test_failed_task_spend_counts_against_accepted_briefs(self):
        second_task = {**self.task, "task_id": "synthetic-failed-task"}
        first_review = self.reviews[0]
        failed_review = {
            **first_review,
            "task_id": second_task["task_id"],
            "earlier_run_costs_usd": [Decimal("0.30"), Decimal("0.10")],
            "result": None,
            "review": {
                "decision": "no_delivery",
                "first_pass_accepted": False,
                "review_minutes": 1,
                "correction_minutes": 0,
                "time_to_approval_seconds": None,
            },
        }
        summary = compare([self.task, second_task], [first_review, failed_review], 60)
        group = summary[first_review["configuration"]]
        self.assertEqual(group["assigned_tasks"], 2)
        self.assertEqual(group["accepted_briefs"], 1)
        self.assertEqual(group["total_cost_per_accepted_brief_usd"], "5.4500")

    def test_unknown_cost_remains_unknown(self):
        row = self.reviews[0]
        row["earlier_run_costs_usd"] = [None]
        group = compare(self.task, [row], 60)[row["configuration"]]
        self.assertIsNone(group["total_cost_per_accepted_brief_usd"])
        self.assertEqual(group["runs_with_unknown_cost"], 1)

    def test_zero_acceptances_have_no_cost_per_accepted_brief(self):
        row = self.reviews[0]
        row["review"]["decision"] = "rejected"
        row["review"]["time_to_approval_seconds"] = None
        group = compare(self.task, [row], 60)[row["configuration"]]
        self.assertEqual(group["accepted_briefs"], 0)
        self.assertIsNone(group["median_time_to_approval_seconds"])
        self.assertIsNone(group["total_cost_per_accepted_brief_usd"])

    def test_requires_a_completed_row_for_each_case_and_configuration(self):
        additional = {**self.task, "task_id": "synthetic-intake-other"}
        with self.assertRaisesRegex(ValueError, "missing completed records"):
            compare([self.task, additional], self.reviews, 60)

    def test_duplicate_reviews_cannot_double_count_spend(self):
        with self.assertRaisesRegex(ValueError, "repeats task"):
            compare(self.task, self.reviews + [deepcopy(self.reviews[0])], 60)

    def test_pilot_has_ten_distinct_valid_tasks(self):
        cases = read_json(PILOT / "cases.json")
        self.assertEqual(len(cases), 10)
        self.assertEqual(len({validate_task(case)["task_id"] for case in cases}), 10)
        self.assertEqual(cases[0], self.task)


if __name__ == "__main__":
    unittest.main()
