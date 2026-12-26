import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from scripts import daily_universe_capture as capture


class MondayTests(unittest.TestCase):
    monday = datetime(2026, 12, 21, 20, 30, tzinfo=timezone.utc)

    def check(self, now, trigger, state="failed"):
        with patch.object(capture, "_systemd_properties", side_effect=[
            {"LastTriggerUSec": trigger}, {"Result": "exit-code", "ActiveState": state}
        ]), patch.object(capture, "_latest_daily_report", return_value=None):
            return capture._require_same_day_mkd_success(
                now=now, timer_unit="timer", service_unit="service", evidence_dir="unused")

    def test_monday_does_not_relabel_saturday(self):
        for state in ("inactive", "failed"):
            self.assertIsNone(self.check(self.monday, "2026-12-19", state))

    def test_never_ignore_concurrency_missing_trigger_or_scheduled_failure(self):
        for offset, trigger, state in [(0, "2026-12-19", "active"),
                                       (0, "(null)", "inactive"),
                                       (0, "2026-12-12", "inactive"),
                                       (0, "2026-12-21", "failed"),
                                       (1, "2026-12-19", "failed"),
                                       (1, "2026-12-22", "failed")]:
            with self.assertRaises(RuntimeError):
                self.check(self.monday + timedelta(days=offset), trigger, state)

    def test_database_clock_and_read_only_enforced(self):
        db = Mock()
        db.execute.return_value.fetchone.return_value = ("market_data_hub", self.monday, "on")
        capture._verify_identity_read(db, self.monday)
        for name, delta, mode in [("other", 0, "on"), ("market_data_hub", 0, "off"),
                                  ("market_data_hub", 61, "on"), ("market_data_hub", -604800, "on")]:
            db.execute.return_value.fetchone.return_value = (
                name, self.monday + timedelta(seconds=delta), mode)
            with self.assertRaises(RuntimeError):
                capture._verify_identity_read(db, self.monday)

    def test_completed_price_failure_is_identity_only(self):
        now = self.monday + timedelta(days=1)
        error = dict(symbol="EXSA.DE", type="IncompleteYahooCandle")
        report = dict(expected=828, processed=828, failed=["EXSA.DE"], errors=[error],
                      end_exclusive="2026-12-22", dry_run=False, success=False)

        def check(**changes):
            with patch.object(capture, "_systemd_properties", side_effect=[
                {"LastTriggerUSec": "2026-12-22"}, {"Result": "exit-code", "ActiveState": "failed"}
            ]), patch.object(capture, "_latest_daily_report",
                             return_value=(now, None, dict(report, **changes), None)):
                return capture._require_same_day_mkd_success(
                    now=now, timer_unit="timer", service_unit="service", evidence_dir="unused")

        self.assertIsNone(check())
        gap = dict(error, type="IncompleteYahooHistory", mic="XETR", currency="EUR",
                   missing_sessions=["2026-12-18"], saved=dict(created=1, unchanged=0, revised=0))
        self.assertIsNone(check(start="2026-12-18", errors=[gap]))
        for days in ([], ["2026-12-19"], ["2026-12-18"] * 2, ["2026-12-18", "2026-12-21"]):
            with self.assertRaises(RuntimeError):
                check(start="2026-12-18", errors=[dict(gap, missing_sessions=days)])
        for change in (dict(processed=827), dict(dry_run=True), dict(errors=[]),
                       dict(errors=[dict(error, type="DatabaseError")]), dict(success=True),
                       dict(failed=["OTHER"]), dict(end_exclusive="2026-12-19")):
            with self.assertRaises(RuntimeError):
                check(**change)
