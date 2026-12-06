import unittest
from datetime import datetime, timezone

from scripts.update_status import MONITORED_REPOS, SCHEDULED_RUN_MAX_AGE, apply_schedule_freshness, classify_checkin_result, classify_claim_state, parse_checkin_record, reset_cycle_date


class ScheduleFreshnessTests(unittest.TestCase):
    def test_chi_sources_are_not_monitored_or_schedule_checked(self):
        for name in ("chi-source", "chi-source-personal"):
            self.assertNotIn(name, MONITORED_REPOS)
            self.assertNotIn(name, SCHEDULED_RUN_MAX_AGE)

    def make_item(self, name, created_at, status="success"):
        return {
            "name": name,
            "created_at": created_at,
            "status": status,
            "business": {
                "business_status": "success",
                "business_label": "正常",
                "metrics": [],
            },
        }

    def test_stale_scheduled_run_becomes_failure(self):
        now = datetime(2026, 10, 19, 12, 0, tzinfo=timezone.utc)
        item = self.make_item("free-game", "2026-10-19T02:00:00Z")
        result = apply_schedule_freshness(item, now)
        self.assertEqual(result["status"], "failure")
        self.assertEqual(result["business"]["business_status"], "failure")
        self.assertIn("排程執行逾期", result["business"]["business_label"])
        self.assertEqual(result["schedule_age_seconds"], 10 * 60 * 60)

    def test_recent_scheduled_run_stays_healthy(self):
        now = datetime(2026, 10, 19, 12, 0, tzinfo=timezone.utc)
        item = self.make_item("free-game", "2026-10-19T11:00:00Z")
        result = apply_schedule_freshness(item, now)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["business"]["business_status"], "success")

    def test_event_driven_repository_is_not_marked_stale(self):
        now = datetime(2026, 10, 19, 12, 0, tzinfo=timezone.utc)
        item = self.make_item("merch", "2026-10-01T00:00:00Z")
        result = apply_schedule_freshness(item, now)
        self.assertEqual(result["status"], "success")
        self.assertNotIn("schedule_age_seconds", result)

    def test_invalid_scheduled_timestamp_is_unknown_not_false_success(self):
        now = datetime(2026, 10, 19, 12, 0, tzinfo=timezone.utc)
        item = self.make_item("bahasign", "not-a-timestamp")
        result = apply_schedule_freshness(item, now)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["business"]["business_status"], "unknown")


class ResetCycleDateTests(unittest.TestCase):
    def test_brawl_stars_before_reset_belongs_to_previous_cycle(self):
        self.assertEqual(
            reset_cycle_date(datetime(2026, 10, 16, 15, 59), 16),
            datetime(2026, 10, 15).date(),
        )

    def test_brawl_stars_at_reset_starts_new_cycle(self):
        self.assertEqual(
            reset_cycle_date(datetime(2026, 10, 16, 16, 0), 16),
            datetime(2026, 10, 16).date(),
        )

    def test_brawl_stars_after_reset_stays_in_new_cycle(self):
        self.assertEqual(
            reset_cycle_date(datetime(2026, 10, 16, 16, 1), 16),
            datetime(2026, 10, 16).date(),
        )

    def test_midnight_reset_before_midnight(self):
        self.assertEqual(
            reset_cycle_date(datetime(2026, 10, 16, 23, 59), 0),
            datetime(2026, 10, 16).date(),
        )

    def test_midnight_reset_at_midnight_starts_new_cycle(self):
        self.assertEqual(
            reset_cycle_date(datetime(2026, 10, 17, 0, 0), 0),
            datetime(2026, 10, 17).date(),
        )

    def test_aware_timestamp_is_converted_to_taipei_before_cycle_check(self):
        # 08:00 UTC is 16:00 in Taiwan, exactly the Brawl Stars reset.
        self.assertEqual(
            reset_cycle_date(datetime(2026, 10, 16, 8, 0, tzinfo=timezone.utc), 16),
            datetime(2026, 10, 16).date(),
        )

    def test_aware_timestamp_just_before_taipei_reset(self):
        # 07:59 UTC is 15:59 in Taiwan, still the previous claim cycle.
        self.assertEqual(
            reset_cycle_date(datetime(2026, 10, 16, 7, 59, tzinfo=timezone.utc), 16),
            datetime(2026, 10, 15).date(),
        )


class ClaimStateClassificationTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 10, 16, 17, 0, tzinfo=timezone.utc)  # 01:00 next day in Taiwan

    def test_success_from_current_cycle_is_success(self):
        result = classify_claim_state({
            "success": True,
            "lastResult": "成功",
            "lastClaimAt": "2026-10-16T12:49:40.969Z",
        }, self.now)
        self.assertEqual(result["result"], "成功")
        self.assertEqual(result["tone"], "good")

    def test_future_claim_timestamp_is_unknown(self):
        result = classify_claim_state({
            "success": True,
            "lastResult": "成功",
            "lastClaimAt": "2026-10-17T12:00:00Z",
        }, self.now)
        self.assertEqual(result["result"], "本輪尚未確認")
        self.assertEqual(result["tone"], "normal")

    def test_missing_account_state_is_unknown(self):
        result = classify_claim_state(None, self.now)
        self.assertEqual(result["result"], "本輪尚未確認")
        self.assertEqual(result["time"], "尚無紀錄")

    def test_success_flag_conflicting_with_result_text_is_unknown(self):
        result = classify_claim_state({
            "success": True,
            "lastResult": "失敗",
            "lastClaimAt": "2026-10-16T12:49:40Z",
        }, self.now)
        self.assertEqual(result["result"], "本輪尚未確認")

    def test_previous_reset_cycle_is_unknown(self):
        result = classify_claim_state({
            "success": True,
            "lastResult": "成功",
            "lastClaimAt": "2026-10-16T07:00:00Z",
        }, self.now)
        self.assertEqual(result["result"], "本輪尚未確認")


class CheckinFreshnessTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 10, 16, 10, 0)

    def test_yesterdays_success_is_unknown_after_midnight(self):
        result = classify_checkin_result("2026-10-15 23:59:59", "簽到成功", self.now)
        self.assertEqual(result["business_status"], "unknown")
        self.assertEqual(result["displayed_result"], "紀錄過期，尚未確認今日簽到")
        self.assertEqual(result["tone"], "normal")

    def test_todays_success_is_success(self):
        result = classify_checkin_result("2026-10-16 00:00:00", "簽到成功", self.now)
        self.assertEqual(result["business_status"], "success")
        self.assertEqual(result["displayed_result"], "簽到成功")
        self.assertEqual(result["tone"], "good")

    def test_todays_failure_is_failure(self):
        result = classify_checkin_result("2026-10-16 09:30:00", "簽到失敗", self.now)
        self.assertEqual(result["business_status"], "failure")
        self.assertEqual(result["tone"], "bad")

    def test_future_timestamp_never_claims_success(self):
        result = classify_checkin_result("2026-10-16 23:59:59", "簽到成功", self.now)
        self.assertEqual(result["business_status"], "unknown")
        self.assertEqual(result["business_label"], "紀錄時間晚於目前時間，無法確認簽到結果")
        self.assertEqual(result["tone"], "normal")

    def test_conflicting_success_and_failure_markers_remain_unknown(self):
        result = classify_checkin_result(
            "2026-10-16 09:30:00", "簽到成功，但其他帳號簽到失敗", self.now
        )
        self.assertEqual(result["business_status"], "unknown")
        self.assertEqual(result["business_label"], "簽到結果文字互相矛盾，無法判讀")
        self.assertEqual(result["tone"], "normal")

    def test_negated_success_phrase_never_claims_success(self):
        result = classify_checkin_result("2026-10-16 09:30:00", "未簽到成功", self.now)
        self.assertEqual(result["business_status"], "unknown")
        self.assertEqual(result["tone"], "normal")

    def test_new_success_phrase_with_negation_never_claims_success(self):
        result = classify_checkin_result(
            "2026-10-16 09:30:00", "已記錄今日成功通知，但未成功", self.now
        )
        self.assertEqual(result["business_status"], "unknown")
        self.assertEqual(result["tone"], "normal")

    def test_new_success_phrase_conflicting_with_failure_remains_unknown(self):
        result = classify_checkin_result(
            "2026-10-16 09:30:00", "✅ 已記錄今日成功通知，但另一帳號簽到失敗", self.now
        )
        self.assertEqual(result["business_status"], "unknown")
        self.assertEqual(result["business_label"], "簽到結果文字互相矛盾，無法判讀")
        self.assertEqual(result["tone"], "normal")

    def test_missing_timestamp_never_claims_success(self):
        result = classify_checkin_result(None, "簽到成功", self.now)
        self.assertEqual(result["business_status"], "unknown")
        self.assertIn("缺少", result["displayed_result"])

    def test_unrecognized_status_today_remains_unknown(self):
        result = classify_checkin_result("2026-10-16 09:30:00", "執行完成，結果未知", self.now)
        self.assertEqual(result["business_status"], "unknown")
        self.assertEqual(result["tone"], "normal")

    def test_aware_utc_timestamp_uses_taipei_calendar_day(self):
        # 2026-10-15 16:30 UTC is 2026-10-16 00:30 in Taiwan.
        result = classify_checkin_result(
            "2026-10-15T16:30:00+00:00", "簽到成功", self.now
        )
        self.assertEqual(result["business_status"], "success")


    def test_malformed_timestamp_never_claims_success(self):
        result = classify_checkin_result("not-a-date", "簽到成功", self.now)
        self.assertEqual(result["business_status"], "unknown")
        self.assertEqual(result["business_label"], "時間戳記格式錯誤，無法確認今日結果")
        self.assertEqual(result["displayed_result"], "簽到時間無法解析，請檢查來源紀錄格式")
        self.assertEqual(result["tone"], "normal")

    def test_impossible_calendar_date_is_not_mislabeled_as_expired(self):
        result = classify_checkin_result("2026-99-99 12:00:00", "簽到成功", self.now)
        self.assertEqual(result["business_status"], "unknown")
        self.assertEqual(result["business_label"], "時間戳記格式錯誤，無法確認今日結果")
        self.assertEqual(result["tone"], "normal")

    def test_unavailable_source_has_distinct_message_from_expired_record(self):
        result = classify_checkin_result(
            None, None, self.now, source_available=False
        )
        self.assertEqual(result["business_status"], "unknown")
        self.assertEqual(result["business_label"], "來源紀錄讀取失敗，無法確認簽到結果")
        self.assertIn("無法讀取來源檔", result["displayed_result"])
        self.assertEqual(result["tone"], "normal")

    def test_unavailable_source_record_never_claims_success(self):
        timestamp, status_line = parse_checkin_record(None)
        result = classify_checkin_result(timestamp, status_line, self.now)
        self.assertEqual(result["business_status"], "unknown")
        self.assertEqual(result["tone"], "normal")
        self.assertIn("缺少", result["displayed_result"])


class CheckinRecordParsingTests(unittest.TestCase):
    def test_apktw_activity_format_parses_last_run_and_result(self):
        record = "# APK.TW Check-in Activity\n\nLast run: 2026-10-16 16:45:07\n\nResult: ✅ 簽到成功\n"
        self.assertEqual(parse_checkin_record(record), ("2026-10-16 16:45:07", "✅ 簽到成功"))

    def test_bahamut_row_timestamp_overrides_unrelated_last_run(self):
        record = (
            "# 巴哈姆特自動簽到\n"
            "Last run: 2026-10-16 23:59:59\n"
            "| 帳號 | 上次簽到時間 | 簽到結果 |\n"
            "| --- | --- | --- |\n"
            "| 帳號 | 2026-10-15 23:58:00 | ✅ 簽到成功 |\n"
        )
        self.assertEqual(parse_checkin_record(record), ("2026-10-15 23:58:00", "✅ 簽到成功"))

    def test_empty_or_unrecognized_record_does_not_invent_result(self):
        self.assertEqual(parse_checkin_record(""), (None, None))
        self.assertEqual(parse_checkin_record("# no status here"), (None, None))

    def test_failure_row_is_parsed(self):
        record = "| 帳號 | 上次簽到時間 | 簽到結果 |\n|---|---|---|\n| A | 2026-10-16 08:00:00 | ❌ 簽到失敗 |"
        self.assertEqual(parse_checkin_record(record), ("2026-10-16 08:00:00", "❌ 簽到失敗"))

    def test_result_line_with_today_already_checked_in_is_parsed(self):
        record = "# Activity\n\nLast run: 2026-10-16 09:30:00\n\nResult: 今日已簽到\n"
        timestamp, status_line = parse_checkin_record(record)
        self.assertEqual(timestamp, "2026-10-16 09:30:00")
        self.assertEqual(status_line, "今日已簽到")
        result = classify_checkin_result(timestamp, status_line, datetime(2026, 10, 16, 10, 0))
        self.assertEqual(result["business_status"], "success")

    def test_negated_success_is_preserved_by_parser_and_classified_unknown(self):
        record = "# Activity\n\nLast run: 2026-10-16 09:30:00\n\nResult: 未簽到成功\n"
        timestamp, status_line = parse_checkin_record(record)
        self.assertEqual(status_line, "未簽到成功")
        result = classify_checkin_result(timestamp, status_line, datetime(2026, 10, 16, 10, 0))
        self.assertEqual(result["business_status"], "unknown")

    def test_bahasign_success_label_is_short_while_details_stay_verbatim(self):
        record = (
            "# 巴哈姆特自動簽到\n"
            "\n"
            "| 項目 | 狀態 |\n"
            "| --- | --- |\n"
            "| 上次執行時間 | 2026-11-17 00:01:20 |\n"
            "| 執行結果 | ✅ 已記錄今日成功通知，當天後續不再發送 Discord 訊息 |\n"
            "| 簽到天數 | 📅 連續簽到：第 958 天 |\n"
        )
        timestamp, status_line = parse_checkin_record(record)
        self.assertEqual(timestamp, "2026-11-17 00:01:20")
        self.assertEqual(status_line, "✅ 已記錄今日成功通知，當天後續不再發送 Discord 訊息")
        result = classify_checkin_result(timestamp, status_line, datetime(2026, 11, 17, 10, 0))
        self.assertEqual(result["business_status"], "success")
        # Card title is the short label, matching the apktw card.
        self.assertEqual(result["business_label"], "✅ 簽到成功")
        # Details row keeps the verbatim source line as evidence.
        self.assertEqual(result["displayed_result"], "✅ 已記錄今日成功通知，當天後續不再發送 Discord 訊息")
        self.assertEqual(result["tone"], "good")

    def test_bahasign_two_column_failure_row_is_parsed(self):
        record = (
            "| 項目 | 狀態 |\n"
            "| --- | --- |\n"
            "| 上次執行時間 | 2026-11-17 00:01:20 |\n"
            "| 執行結果 | ❌ 簽到失敗 |\n"
        )
        timestamp, status_line = parse_checkin_record(record)
        self.assertEqual(timestamp, "2026-11-17 00:01:20")
        self.assertEqual(status_line, "❌ 簽到失敗")
        result = classify_checkin_result(timestamp, status_line, datetime(2026, 11, 17, 10, 0))
        self.assertEqual(result["business_status"], "failure")
        self.assertEqual(result["tone"], "bad")

    def test_short_success_notification_phrase_is_not_a_marker(self):
        # "未發送成功通知" must not be read as a result: the marker is the
        # full "已記錄今日成功通知" phrase, not the shorter "成功通知".
        record = (
            "| 項目 | 狀態 |\n"
            "| --- | --- |\n"
            "| 上次執行時間 | 2026-11-17 00:01:20 |\n"
            "| 執行結果 | 未發送成功通知 |\n"
        )
        timestamp, status_line = parse_checkin_record(record)
        self.assertEqual(timestamp, "2026-11-17 00:01:20")
        self.assertIsNone(status_line)
        result = classify_checkin_result(timestamp, status_line, datetime(2026, 11, 17, 10, 0))
        self.assertEqual(result["business_status"], "unknown")

    def test_apktw_three_column_row_still_classifies_success(self):
        record = (
            "| 帳號 | 上次簽到時間 | 簽到結果 |\n"
            "| --- | --- | --- |\n"
            "| APK.TW 帳號 | 2026-10-16 09:30:00 | ✅ 簽到成功 |\n"
        )
        timestamp, status_line = parse_checkin_record(record)
        self.assertEqual((timestamp, status_line), ("2026-10-16 09:30:00", "✅ 簽到成功"))
        result = classify_checkin_result(timestamp, status_line, datetime(2026, 10, 16, 10, 0))
        self.assertEqual(result["business_status"], "success")
        # Success recognised via the plain phrase keeps its own label.
        self.assertEqual(result["business_label"], "✅ 簽到成功")
        self.assertEqual(result["displayed_result"], "✅ 簽到成功")


if __name__ == "__main__":
    unittest.main()
