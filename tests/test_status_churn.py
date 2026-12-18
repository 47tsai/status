"""Unchanged status must not churn status.json commits every 10 minutes."""

import copy
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "update_status", ROOT / "scripts" / "update_status.py"
)
update_status = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update_status)


def payload(**overrides):
    base = {
        "generated_at": "2026-12-18T08:00:00+00:00",
        "repository_count": 2,
        "repositories": [
            {
                "name": "nav",
                "status": "success",
                "event": "push",
                "updated_at": "2026-12-18T07:00:00Z",
                "schedule_age_seconds": 3600,
                "business": {"business_status": "success", "metrics": []},
            },
            {
                "name": "vps-01",
                "status": "success",
                "event": "healthcheck",
                "updated_at": "2026-12-18T08:00:00+00:00",
                "created_at": "2026-12-18T08:00:00+00:00",
                "business": {"business_status": "success", "metrics": []},
            },
        ],
    }
    base.update(overrides)
    return base


class ChurnTests(unittest.TestCase):
    def test_volatile_timestamps_only_is_not_a_change(self):
        old = payload()
        new = copy.deepcopy(old)
        new["generated_at"] = "2026-12-18T08:10:00+00:00"
        new["repositories"][0]["schedule_age_seconds"] = 4200
        new["repositories"][1]["updated_at"] = "2026-12-18T08:10:00+00:00"
        new["repositories"][1]["created_at"] = "2026-12-18T08:10:00+00:00"
        self.assertFalse(update_status.payload_changed(old, new))

    def test_status_transition_is_a_change(self):
        old = payload()
        new = copy.deepcopy(old)
        new["repositories"][1]["status"] = "failure"
        new["repositories"][1]["business"]["business_status"] = "failure"
        self.assertTrue(update_status.payload_changed(old, new))

    def test_new_workflow_run_is_a_change(self):
        old = payload()
        new = copy.deepcopy(old)
        new["repositories"][0]["updated_at"] = "2026-12-18T08:05:00Z"
        self.assertTrue(update_status.payload_changed(old, new))

    def test_freshness_age_label_only_is_not_a_change(self):
        old = payload()
        old["repositories"][0]["status"] = "failure"
        old["repositories"][0]["monitor_warning"] = "最近一次排程執行距今 5.0 小時，超過 4 小時門檻"
        old["repositories"][0]["business"]["metrics"] = [
            {"label": "排程新鮮度", "value": "5.0 小時", "tone": "bad"}
        ]
        new = copy.deepcopy(old)
        new["repositories"][0]["monitor_warning"] = "最近一次排程執行距今 5.2 小時，超過 4 小時門檻"
        new["repositories"][0]["business"]["metrics"][0]["value"] = "5.2 小時"
        self.assertFalse(update_status.payload_changed(old, new))


if __name__ == "__main__":
    unittest.main()
