"""Unchanged status must not churn status.json commits every 10 minutes."""

import copy
import importlib.util
import io
import json
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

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

    def test_repository_reorder_only_is_not_a_change(self):
        old = payload()
        new = copy.deepcopy(old)
        new["repositories"] = list(reversed(new["repositories"]))
        self.assertFalse(update_status.payload_changed(old, new))
        # Reorder plus a real status flip is still a change.
        new["repositories"][0]["status"] = "failure"
        self.assertTrue(update_status.payload_changed(old, new))

    def _free_game_payload(self):
        return {
            "generated_at": "2026-12-27T08:00:00+00:00",
            "repository_count": 1,
            "repositories": [
                {
                    "name": "free-game",
                    "status": "success",
                    "workflow": "4Gamers RSS Ingestion",
                    "event": "schedule",
                    "run_url": "https://github.com/47tsai/free-game/actions/runs/1",
                    "created_at": "2026-12-27T07:00:00Z",
                    "updated_at": "2026-12-27T07:00:40Z",
                    "duration_seconds": 40,
                    "commit_message": "catalog update",
                    "schedule_age_seconds": 3600,
                    "business": {
                        "business_status": "success",
                        "business_label": "4Gamers 掃描與 FGC 同步正常",
                        "metrics": [{"label": "累積遊戲／文章", "value": "52／42", "tone": "normal"}],
                        "details": [
                            {"label": "4Gamers RSS 掃描", "result": "success",
                             "time": "2026-12-27 15:00:40", "tone": "good"},
                            {"label": "遊戲目錄 data/catalog/games.json",
                             "result": "可讀取 · 52 筆遊戲",
                             "time": "2026-12-27 15:00:35", "tone": "good"},
                        ],
                    },
                }
            ],
        }

    def test_free_game_alternating_run_identity_only_is_not_a_change(self):
        old = self._free_game_payload()
        new = copy.deepcopy(old)
        item = new["repositories"][0]
        item["workflow"] = "FGC Claim Sync"
        item["event"] = "workflow_dispatch"
        item["run_url"] = "https://github.com/47tsai/free-game/actions/runs/2"
        item["created_at"] = "2026-12-27T08:00:00Z"
        item["updated_at"] = "2026-12-27T08:00:20Z"
        item["duration_seconds"] = 20
        item["commit_message"] = "sync"
        item["schedule_age_seconds"] = 60
        item["business"]["details"][0]["time"] = "2026-12-27 16:00:20"
        item["business"]["details"][1]["time"] = "2026-12-27 16:00:15"
        self.assertFalse(update_status.payload_changed(old, new))

    def test_free_game_failure_or_count_change_is_not_hidden(self):
        old = self._free_game_payload()
        failed = copy.deepcopy(old)
        failed["repositories"][0]["status"] = "failure"
        failed["repositories"][0]["business"]["business_status"] = "failure"
        failed["repositories"][0]["business"]["details"][0]["result"] = "failure"
        self.assertTrue(update_status.payload_changed(old, failed))
        grew = copy.deepcopy(old)
        grew["repositories"][0]["business"]["metrics"][0]["value"] = "53／43"
        grew["repositories"][0]["business"]["details"][1]["result"] = "可讀取 · 53 筆遊戲"
        self.assertTrue(update_status.payload_changed(old, grew))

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


def http_error(code):
    return urllib.error.HTTPError("https://example.invalid/", code, "err", None, None)


class SourceFetchRetryTests(unittest.TestCase):
    """Transient source-read failures must not flip cards to unknown."""

    def test_raw_prefers_contents_api(self):
        with patch.object(update_status, "get_text", return_value="record") as get_text:
            self.assertEqual(update_status.raw("apktwsign", "activity.md"), "record")
        url, headers = get_text.call_args[0]
        self.assertIn("api.github.com/repos/47tsai/apktwsign/contents/activity.md", url)
        self.assertEqual(headers["Accept"], "application/vnd.github.raw+json")

    def test_raw_retries_transient_then_falls_back_to_raw_url(self):
        side_effects = [http_error(503), http_error(429), "record"]
        with patch.object(update_status, "get_text", side_effect=side_effects) as get_text, \
                patch.object(update_status.time, "sleep"):
            self.assertEqual(update_status.raw("bahasign", "README.md"), "record")
        self.assertEqual(get_text.call_count, 3)
        self.assertIn("raw.githubusercontent.com", get_text.call_args[0][0])

    def test_raw_non_transient_api_error_goes_straight_to_fallback(self):
        side_effects = [http_error(404), "record"]
        with patch.object(update_status, "get_text", side_effect=side_effects) as get_text, \
                patch.object(update_status.time, "sleep") as sleep:
            self.assertEqual(update_status.raw("bahasign", "README.md"), "record")
        self.assertEqual(get_text.call_count, 2)
        sleep.assert_not_called()

    def test_raw_returns_none_only_after_every_route_fails(self):
        with patch.object(update_status, "get_text",
                          side_effect=urllib.error.URLError("down")) as get_text, \
                patch.object(update_status.time, "sleep"):
            self.assertIsNone(update_status.raw("apktwsign", "activity.md"))
        # Two attempts on each of the two routes.
        self.assertEqual(get_text.call_count, 4)

    def test_get_json_retries_transient_failure(self):
        body = io.BytesIO(json.dumps({"ok": True}).encode())
        with patch.object(update_status.urllib.request, "urlopen",
                          side_effect=[http_error(502), body]) as urlopen, \
                patch.object(update_status.time, "sleep"):
            self.assertEqual(update_status.get_json("https://api.github.com/x"), {"ok": True})
        self.assertEqual(urlopen.call_count, 2)

    def test_get_json_does_not_retry_non_transient_failure(self):
        with patch.object(update_status.urllib.request, "urlopen",
                          side_effect=http_error(404)) as urlopen, \
                patch.object(update_status.time, "sleep"):
            with self.assertRaises(urllib.error.HTTPError):
                update_status.get_json("https://api.github.com/x")
        self.assertEqual(urlopen.call_count, 1)

    def test_health_check_reprobes_once_before_reporting_failure(self):
        with patch.object(update_status, "_health_check_once",
                          side_effect=[{"ok": False}, {"ok": True}]) as probe, \
                patch.object(update_status.time, "sleep"):
            self.assertEqual(update_status.health_check("https://example.invalid/"), {"ok": True})
        self.assertEqual(probe.call_count, 2)

    def test_health_check_still_fails_when_both_probes_fail(self):
        with patch.object(update_status, "_health_check_once",
                          side_effect=[{"ok": False}, {"ok": False, "status": 503}]) as probe, \
                patch.object(update_status.time, "sleep"):
            result = update_status.health_check("https://example.invalid/")
        self.assertEqual(result["status"], 503)
        self.assertEqual(probe.call_count, 2)

    def test_health_check_success_is_not_reprobed(self):
        with patch.object(update_status, "_health_check_once",
                          return_value={"ok": True}) as probe:
            self.assertEqual(update_status.health_check("https://example.invalid/"), {"ok": True})
        probe.assert_called_once()


if __name__ == "__main__":
    unittest.main()
