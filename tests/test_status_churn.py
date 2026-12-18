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

    def test_response_time_metric_only_is_not_a_change(self):
        old = payload()
        old["repositories"][1]["business"]["metrics"] = [
            {"label": "回應時間", "value": "122 ms", "tone": "normal"}
        ]
        new = copy.deepcopy(old)
        new["repositories"][1]["business"]["metrics"][0]["value"] = "157 ms"
        self.assertFalse(update_status.payload_changed(old, new))
        # Losing the measurement entirely is a real state change.
        new["repositories"][1]["business"]["metrics"][0]["value"] = "未取得"
        self.assertTrue(update_status.payload_changed(old, new))

    def test_detail_latency_tail_only_is_not_a_change(self):
        old = payload()
        old["repositories"][1]["business"]["details"] = [
            {"label": "Alist",
             "result": "HTTP 200 · HTTP 與基本頁面內容檢查通過 · 682 ms",
             "time": "", "tone": "good"}
        ]
        new = copy.deepcopy(old)
        new["repositories"][1]["business"]["details"][0]["result"] = (
            "HTTP 200 · HTTP 與基本頁面內容檢查通過 · 477 ms"
        )
        self.assertFalse(update_status.payload_changed(old, new))
        # The outcome text before the latency tail still gates the change.
        new["repositories"][1]["business"]["details"][0]["result"] = (
            "非 HTTP 200 · HTTP 502 · 477 ms"
        )
        self.assertTrue(update_status.payload_changed(old, new))

    def _status_self_payload(self):
        return {
            "generated_at": "2026-12-18T08:00:00+00:00",
            "repository_count": 1,
            "repositories": [
                {
                    "name": "status",
                    "status": "success",
                    "event": "workflow_dispatch",
                    "run_url": "https://github.com/47tsai/status/actions/runs/1",
                    "created_at": "2026-12-18T07:50:00Z",
                    "updated_at": "2026-12-18T07:51:05Z",
                    "duration_seconds": 65,
                    "commit_message": "chore: update project business status",
                    "schedule_age_seconds": 600,
                    "business": {
                        "business_status": "success",
                        "business_label": "資料更新成功",
                        "metrics": [],
                        "details": [
                            {"label": "最近更新工作流程", "result": "資料更新成功",
                             "time": "2026-12-18 15:51:05", "tone": "good"}
                        ],
                    },
                }
            ],
        }

    def test_status_self_run_fields_only_is_not_a_change(self):
        old = self._status_self_payload()
        new = copy.deepcopy(old)
        item = new["repositories"][0]
        item["event"] = "schedule"
        item["run_url"] = "https://github.com/47tsai/status/actions/runs/2"
        item["created_at"] = "2026-12-18T08:00:00Z"
        item["updated_at"] = "2026-12-18T08:01:12Z"
        item["duration_seconds"] = 72
        item["commit_message"] = "fix: something else"
        item["schedule_age_seconds"] = 60
        item["business"]["details"][0]["time"] = "2026-12-18 16:01:12"
        self.assertFalse(update_status.payload_changed(old, new))

    def test_status_self_failure_is_not_hidden(self):
        old = self._status_self_payload()
        new = copy.deepcopy(old)
        item = new["repositories"][0]
        item["status"] = "failure"
        item["run_url"] = "https://github.com/47tsai/status/actions/runs/2"
        item["updated_at"] = "2026-12-18T08:01:12Z"
        item["business"]["business_status"] = "failure"
        item["business"]["business_label"] = "資料更新失敗"
        item["business"]["details"][0]["result"] = "資料更新失敗"
        item["business"]["details"][0]["time"] = "2026-12-18 16:01:12"
        item["business"]["details"][0]["tone"] = "bad"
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
