import json
import fcntl
import os
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts.scheduled_scanner import (
    run_daily_scan, validate_mkd_report, wait_for_mkd_success,
)


class Response:
    def __init__(self, value):
        self.payload = json.dumps(value).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.payload


class ScheduledScannerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.evidence = self.root / "mkd-evidence"
        self.evidence.mkdir(mode=0o700)
        self.state = self.root / "state"
        self.mkd_lock = self.root / "daily-eod.lock"
        self.mkd_lock.write_bytes(b"")
        self.now = datetime(2026, 12, 8, 13, 10, tzinfo=timezone.utc)
        self.report_stamp = datetime(2026, 12, 8, 13, 7, tzinfo=timezone.utc)

    def write_report(self, *, success=True, failed=None, expected=800, processed=800,
                     stamp=None, end_exclusive="2026-12-08"):
        stamp = stamp or self.report_stamp
        path = self.evidence / f"daily-{stamp:%Y%m%dT%H%M%SZ}.json"
        path.write_text(json.dumps({"success": success, "expected": expected,
                                    "processed": processed, "failed": failed or [],
                                    "end_exclusive": end_exclusive}), encoding="utf-8")
        return path

    def runner(self, *, active=False, result="success", trigger="Tue 2026-12-08 14:00:00 CET"):
        def call(args, **kwargs):
            unit = args[3]
            if unit == "mkd-daily-eod.timer":
                output = f"LastTriggerUSec={trigger}\n"
            else:
                state = "active" if active else "inactive"
                output = f"ActiveState={state}\nResult={result}\n"
            return SimpleNamespace(stdout=output, returncode=0)
        return call

    def test_report_requires_success_complete_expected_window(self):
        validate_mkd_report({"success": True, "expected": 800, "processed": 800,
                             "failed": [], "end_exclusive": "2026-12-08"},
                            utc_day=date(2026, 12, 8), stamp=self.report_stamp)
        for bad, message in [
            ({"success": False, "expected": 800, "processed": 800, "failed": [],
              "end_exclusive": "2026-12-08"}, "success is not true"),
            ({"success": True, "expected": 800, "processed": 799, "failed": [],
              "end_exclusive": "2026-12-08"}, "incomplete coverage"),
            ({"success": True, "expected": 800, "processed": 800, "failed": ["X"],
              "end_exclusive": "2026-12-08"}, "residual failed"),
        ]:
            with self.subTest(message=message), self.assertRaisesRegex(RuntimeError, message):
                validate_mkd_report(bad, utc_day=date(2026, 12, 8), stamp=self.report_stamp)

    def test_waits_until_mkd_stops_and_current_success_report_exists(self):
        self.write_report(stamp=datetime(2026, 12, 8, 1, 0, tzinfo=timezone.utc))
        self.write_report()
        calls = {"service": 0}

        def runner(args, **kwargs):
            unit = args[3]
            if unit.endswith("timer"):
                return SimpleNamespace(stdout="LastTriggerUSec=Tue 2026-12-08 14:00:00 CET\n", returncode=0)
            calls["service"] += 1
            state = "active" if calls["service"] == 1 else "inactive"
            return SimpleNamespace(stdout=f"ActiveState={state}\nResult=success\n", returncode=0)

        result = wait_for_mkd_success(evidence_dir=self.evidence,
            timer_unit="mkd-daily-eod.timer", service_unit="mkd-daily-eod.service",
            utc_day=date(2026, 12, 8), paris_day=date(2026, 12, 8), wait_seconds=20,
            poll_seconds=1, runner=runner, sleep_fn=lambda _: None, monotonic_fn=lambda: 0)
        self.assertEqual(result["report"]["processed"], 800)
        self.assertEqual(calls["service"], 2)

    def test_no_current_timer_trigger_or_bad_report_fails_without_scan(self):
        self.write_report(success=False)
        with self.assertRaisesRegex(TimeoutError, "timed out"):
            wait_for_mkd_success(evidence_dir=self.evidence,
                timer_unit="mkd-daily-eod.timer", service_unit="mkd-daily-eod.service",
                utc_day=date(2026, 12, 8), paris_day=date(2026, 12, 8), wait_seconds=0,
                runner=self.runner(trigger="Mon 2026-12-07 14:00:00 CET"),
                sleep_fn=lambda _: None, monotonic_fn=iter((0, 1)).__next__)
        with self.assertRaisesRegex(RuntimeError, "success is not true"):
            wait_for_mkd_success(evidence_dir=self.evidence,
                timer_unit="mkd-daily-eod.timer", service_unit="mkd-daily-eod.service",
                utc_day=date(2026, 12, 8), paris_day=date(2026, 12, 8), wait_seconds=10,
                runner=self.runner(), sleep_fn=lambda _: None, monotonic_fn=lambda: 0)

    def test_daily_run_calls_only_health_and_scan_and_is_idempotent(self):
        self.write_report()
        requests = []

        def opener(request, timeout):
            requests.append((request.method, request.full_url, timeout))
            if request.full_url.endswith("/health"):
                return Response({"status": "ok", "mode": "research_only"})
            if request.full_url.endswith("/research-scan"):
                return Response({"source": "MKD_MIXED_RESEARCH",
                    "scanner_mode": "MKD_UNVERIFIED_RESEARCH_ONLY",
                    "certified": False, "backtest_eligible": False,
                    "paper_eligible": False, "research_only": True,
                    "research_warning": "RESEARCH ONLY — unverified bars",
                    "end": "2026-12-07", "as_of": "2026-12-08T14:35:00+00:00",
                    "unique_candidates": 2,
                    "ranked": [{"instrument_id": "a", "paper_eligible": False,
                        "backtest_eligible": False, "certified": False,
                        "research_only": True, "research_warning": "RESEARCH ONLY",
                        "signal_provenance": {"point_in_time_verified": False,
                            "paper_eligible": False, "bars_sha256": "a"*64}}],
                    "rejected": [{"reason_code": "history_incomplete",
                                   "quality_status": None}]})
            mic = json.loads(request.data)["mic"]
            return Response({"scanner_mode": "MKD_QUALIFIED_ONLY", "paper_eligible": False,
                             "end": "2026-12-07", "as_of": "2026-12-08T14:30:00+00:00",
                             "unique_candidates": 2, "ranked": [],
                             "rejected": [{"reason_code": "data_quality",
                                           "quality_status": "staged_unverified"},
                                          {"reason_code": "history_incomplete",
                                           "quality_status": None}]})

        args = dict(api_base="http://127.0.0.1:8012", evidence_dir=self.evidence,
                    state_dir=self.state, mkd_lock_path=self.mkd_lock,
                    timer_unit="mkd-daily-eod.timer", service_unit="mkd-daily-eod.service",
                    markets=("XNAS", "XPAR"), now=self.now, wait_seconds=1,
                    runner=self.runner(), opener=opener, sleep_fn=lambda _: None,
                    monotonic_fn=lambda: 0,
                    now_fn=lambda: datetime(2026, 12, 8, 14, 35, tzinfo=timezone.utc))
        result = run_daily_scan(**args)
        self.assertEqual(result["status"], "success")
        self.assertEqual([request[1].rsplit("/", 1)[-1] for request in requests],
                         ["health", "scan", "research-scan", "scan", "research-scan"])
        self.assertTrue(all("paper" not in request[1] for request in requests))
        state = json.loads(Path(result["state"]).read_text())
        self.assertEqual(state["paper_calls"], 0)
        self.assertEqual(state["ledger_writes"], 0)
        self.assertEqual(state["markets"][0]["rejection_reasons"],
                         {"data_quality": 1, "history_incomplete": 1})
        self.assertEqual(state["scan_reports"]["XNAS"]["rejected"][0]["quality_status"],
                         "staged_unverified")
        self.assertEqual(state["observed_research_reports"]["XNAS"]["source"],
                         "MKD_MIXED_RESEARCH")
        self.assertEqual(state["markets"][0]["observed_research"]["ranked_count"], 1)
        self.assertFalse(state["markets"][0]["observed_research"]["paper_eligible"])
        self.assertEqual(len(state["markets"][0]["report_sha256"]), 64)
        duplicate = run_daily_scan(**args)
        self.assertEqual(duplicate["status"], "duplicate_skipped")
        self.assertEqual(len(requests), 5)

    def test_default_scan_resolves_and_scans_every_current_mkd_market(self):
        self.write_report()
        requests=[]
        markets=[{"mic":"XATH","active_instruments":1,"active_scan_candidates":1},
                 {"mic":"XNAS","active_instruments":1,"active_scan_candidates":1}]
        def opener(request,timeout):
            path=request.full_url.rsplit("/",1)[-1]
            requests.append(path)
            if path=="health":return Response({"status":"ok","mode":"research_only"})
            if path=="scan-markets":
                return Response({"source":"MarketDataHub","scope":"active_yahoo_equities_EUR_USD",
                                 "markets":markets,"market_count":2,"active_market_instruments":2,
                                 "active_scan_candidates":2})
            if path=="research-scan":
                mic=json.loads(request.data)["mic"]
                return Response({"source":"MKD_MIXED_RESEARCH",
                    "scanner_mode":"MKD_UNVERIFIED_RESEARCH_ONLY",
                    "certified":False,"backtest_eligible":False,"paper_eligible":False,
                    "research_only":True,"end":"2026-12-07",
                    "as_of":"2026-12-08T14:35:00+00:00","market":mic,
                    "unique_candidates":1,"ranked":[],"rejected":[{"reason_code":"history_incomplete"}]})
            mic=json.loads(request.data)["mic"]
            return Response({"scanner_mode":"MKD_QUALIFIED_ONLY","paper_eligible":False,
                             "end":"2026-12-07","as_of":"2026-12-08T14:30:00+00:00",
                             "unique_candidates":1,"ranked":[],
                             "rejected":[{"reason_code":"history_incomplete"}],"market":mic})
        result=run_daily_scan(api_base="http://127.0.0.1:8012",evidence_dir=self.evidence,
            state_dir=self.state,mkd_lock_path=self.mkd_lock,timer_unit="mkd-daily-eod.timer",
            service_unit="mkd-daily-eod.service",now=self.now,wait_seconds=1,
            runner=self.runner(),opener=opener,sleep_fn=lambda _:None,monotonic_fn=lambda:0,
            now_fn=lambda:datetime(2026,12,8,14,35,tzinfo=timezone.utc))
        self.assertEqual(result["status"],"success")
        self.assertEqual(requests,["health","scan-markets","scan","research-scan",
                                   "scan","research-scan"])
        state=json.loads(Path(result["state"]).read_text())
        self.assertEqual([market["mic"] for market in state["markets"]],["XATH","XNAS"])
        self.assertEqual(state["mkd_universe"]["active_market_instruments"],2)
        self.assertEqual(state["mkd_universe"]["active_scan_candidates"],2)
        self.assertEqual(state["paper_calls"],0)
        self.assertEqual(state["ledger_writes"],0)

    def test_default_scan_rejects_bad_or_incomplete_mkd_universe_before_scan(self):
        self.write_report()
        requested=[]
        def opener(request,timeout):
            path=request.full_url.rsplit("/",1)[-1]
            requested.append(path)
            if path=="health":return Response({"status":"ok","mode":"research_only"})
            return Response({"source":"MarketDataHub","scope":"active_yahoo_equities_EUR_USD",
                             "markets":[{"mic":"XATH","active_instruments":0}]})
        with self.assertRaisesRegex(RuntimeError,"invalid or duplicate MICs"):
            run_daily_scan(api_base="http://127.0.0.1:8012",evidence_dir=self.evidence,
                state_dir=self.state,mkd_lock_path=self.mkd_lock,timer_unit="mkd-daily-eod.timer",
                service_unit="mkd-daily-eod.service",now=self.now,wait_seconds=1,
                runner=self.runner(),opener=opener,sleep_fn=lambda _:None,monotonic_fn=lambda:0,
                now_fn=lambda:datetime(2026,12,8,14,35,tzinfo=timezone.utc))
        self.assertEqual(requested,["health","scan-markets"])
        state=json.loads(next(self.state.glob("*.json")).read_text())
        self.assertEqual(state["status"],"failed_closed")
        self.assertNotIn("paper_calls",state)
        self.assertNotIn("ledger_writes",state)

    def test_default_scan_rejects_inconsistent_universe_counts(self):
        self.write_report()
        requested=[]
        def opener(request,timeout):
            path=request.full_url.rsplit("/",1)[-1]
            requested.append(path)
            if path=="health":return Response({"status":"ok","mode":"research_only"})
            return Response({"source":"MarketDataHub","scope":"active_yahoo_equities_EUR_USD",
                             "markets":[{"mic":"XATH","active_instruments":10,
                                         "active_scan_candidates":10}],
                             "market_count":1,"active_market_instruments":11,
                             "active_scan_candidates":10})
        with self.assertRaisesRegex(RuntimeError,"counts or ordering are inconsistent"):
            run_daily_scan(api_base="http://127.0.0.1:8012",evidence_dir=self.evidence,
                state_dir=self.state,mkd_lock_path=self.mkd_lock,timer_unit="mkd-daily-eod.timer",
                service_unit="mkd-daily-eod.service",now=self.now,wait_seconds=1,
                runner=self.runner(),opener=opener,sleep_fn=lambda _:None,monotonic_fn=lambda:0,
                now_fn=lambda:datetime(2026,12,8,14,35,tzinfo=timezone.utc))
        self.assertEqual(requested,["health","scan-markets"])
        state=json.loads(next(self.state.glob("*.json")).read_text())
        self.assertEqual(state["status"],"failed_closed")
        self.assertNotIn("paper_calls",state)
        self.assertNotIn("ledger_writes",state)

    def test_requires_local_api_and_paper_disabled(self):
        with self.assertRaisesRegex(ValueError, "local HTTP only"):
            run_daily_scan(api_base="https://example.test", evidence_dir=self.evidence,
                           state_dir=self.state, mkd_lock_path=self.mkd_lock)
        with patch.dict(os.environ, {"QE_ENABLE_PAPER": "1"}):
            with self.assertRaisesRegex(RuntimeError, "QE_ENABLE_PAPER=0"):
                run_daily_scan(api_base="http://127.0.0.1:8012", evidence_dir=self.evidence,
                               state_dir=self.state, mkd_lock_path=self.mkd_lock)

    def test_systemd_templates_schedule_after_mkd_and_disable_paper(self):
        root = Path(__file__).resolve().parents[1]
        timer = (root / "systemd/quantedge-research-scan@.timer").read_text()
        service = (root / "systemd/quantedge-research-scan@.service").read_text()
        self.assertIn("OnCalendar=Tue..Sat *-*-* 13:05:00 UTC", timer)
        self.assertIn("mkd-daily-eod.timer", service)
        self.assertIn("Environment=QE_ENABLE_PAPER=0", service)
        self.assertNotIn("QE_PAPER_DSN", service)
        self.assertIn("scheduled_scanner", service)

    def test_mkd_lock_contention_fails_before_any_api_call(self):
        self.write_report()
        requested = []
        with self.mkd_lock.open("rb") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(RuntimeError, "MKD collection is concurrent"):
                run_daily_scan(api_base="http://127.0.0.1:8012", evidence_dir=self.evidence,
                    state_dir=self.state, mkd_lock_path=self.mkd_lock,
                    timer_unit="mkd-daily-eod.timer", service_unit="mkd-daily-eod.service",
                    markets=("XNAS",), now=self.now, wait_seconds=1,
                    runner=self.runner(), opener=lambda *args, **kwargs: requested.append(args),
                    sleep_fn=lambda _: None, monotonic_fn=lambda: 0)
        self.assertEqual(requested, [])
        state = json.loads(next(self.state.glob("*.json")).read_text())
        self.assertEqual(state["status"], "failed_closed")


if __name__ == "__main__":
    unittest.main()
