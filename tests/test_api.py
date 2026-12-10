import unittest
import os
import json
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4
from fastapi import HTTPException
from fastapi.testclient import TestClient
from quantedge.api import app, daily_scan, scan_markets, ScanRequest, read_scheduled_scan_status, scheduled_scan_status
from quantedge.api import PortfolioBacktestRequest, portfolio_backtest


class APITests(unittest.TestCase):
    def test_health(self):
        self.assertEqual(TestClient(app).get("/health").json()["mode"], "research_only")

    def test_scheduled_scan_status_summarizes_private_state_without_raw_rows(self):
        with tempfile.TemporaryDirectory() as temporary:
            state_dir = Path(temporary)
            state_dir.chmod(0o700)
            path = state_dir / "2026-12-08.json"
            path.write_text(json.dumps({
                "date_utc": "2026-12-08", "status": "success",
                "started_at": "2026-12-08T18:51:35+00:00",
                "finished_at": "2026-12-08T18:51:38+00:00",
                "mkd_report": {"sha256": "a" * 64},
                "markets": [{"mic": "XNAS", "unique_candidates": 159,
                    "ranked_count": 0, "rejected_count": 159,
                    "rejection_reasons": {"data_quality": 159},
                    "quality_statuses": ["staged_unverified"], "end": "2026-12-08",
                    "observed_research": {"mic":"XNAS","end":"2026-12-07",
                        "as_of":"2026-12-08T18:51:35+00:00",
                        "unique_candidates":2,"ranked_count":1,"rejected_count":1,
                        "rejection_reasons":{"history_incomplete":1},
                        "quality_statuses":["unverified_mixed"],
                        "scanner_mode":"MKD_UNVERIFIED_RESEARCH_ONLY",
                        "paper_eligible":False,"backtest_eligible":False,
                        "certified":False,"report_sha256":"b"*64,
                        "raw_rows":[{"close":99.5}]} }],
                "paper_calls": 0, "ledger_writes": 0,
                "execution_authorized": False,
                "scan_reports": {"XNAS": {"rejected": [{"instrument_id": "raw-id"}]}},
            }), encoding="utf-8")
            path.chmod(0o600)
            body = read_scheduled_scan_status(state_dir)
        self.assertEqual(body["status"], "success")
        self.assertEqual(body["markets"][0]["rejection_reasons"], {"data_quality": 159})
        self.assertEqual(body["markets"][0]["quality_statuses"], ["staged_unverified"])
        self.assertFalse(body["execution_authorized"])
        self.assertNotIn("scan_reports", body)
        observed=body["markets"][0]["observed_research"]
        self.assertEqual(observed["ranked_count"],1)
        self.assertFalse(observed["paper_eligible"])
        self.assertNotIn("raw_rows",observed)

    def test_scheduled_scan_status_reports_no_run_and_rejects_bad_permissions(self):
        with tempfile.TemporaryDirectory() as temporary:
            state_dir = Path(temporary)
            state_dir.chmod(0o700)
            self.assertEqual(read_scheduled_scan_status(state_dir)["status"], "not_run")
            state_dir.chmod(0o755)
            with self.assertRaises(HTTPException) as raised:
                read_scheduled_scan_status(state_dir)
            self.assertEqual(raised.exception.status_code, 503)
            self.assertEqual(raised.exception.detail, "Scheduled scanner status is unreadable")

    def test_running_scan_does_not_infer_missing_paper_counters(self):
        with tempfile.TemporaryDirectory() as temporary:
            state_dir = Path(temporary)
            state_dir.chmod(0o700)
            path = state_dir / "2026-12-08.json"
            path.write_text(json.dumps({
                "date_utc": "2026-12-08", "status": "running",
                "markets": [], "execution_authorized": False,
            }), encoding="utf-8")
            path.chmod(0o600)
            body = read_scheduled_scan_status(state_dir)
        self.assertIsNone(body["paper_calls"])
        self.assertIsNone(body["ledger_writes"])

    def test_scheduled_scan_route_reads_only_configured_state(self):
        with tempfile.TemporaryDirectory() as temporary, \
             patch.dict(os.environ, {"QE_SCAN_STATE_DIR": temporary}):
            Path(temporary).chmod(0o700)
            body = scheduled_scan_status()
        self.assertEqual(body["status"], "not_run")
        self.assertFalse(body["execution_authorized"])
    def test_invalid_request(self):
        self.assertEqual(TestClient(app).post("/research",json={}).status_code,422)

    def test_paper_valuation_defaults_to_ecb(self):
        schema = TestClient(app).get("/openapi.json").json()
        params = schema["paths"]["/paper/valuation"]["get"]["parameters"]
        defaults = {p["name"]: p["schema"]["default"] for p in params}
        self.assertEqual(defaults, {"provider": "yahoo", "fx_provider": "ecb"})

    def test_scanner_contract_is_marketdatahub_only(self):
        schema=TestClient(app).get("/openapi.json").json()
        params=schema["paths"]["/scan"]["post"]["requestBody"]["content"]["application/json"]["schema"]
        ref=params["$ref"].rsplit("/",1)[-1]
        properties=schema["components"]["schemas"][ref]["properties"]
        self.assertEqual(set(properties),{"mic","start","end"})
        self.assertNotIn("observed",schema["paths"]["/scan"]["post"].get("parameters",[]))

    def test_multi_asset_backtest_fails_closed_without_dated_universe(self):
        response=TestClient(app).post("/portfolio-backtest",json={"mic":"XPAR","start":"2026-01-02","end":"2026-01-30"})
        self.assertEqual(response.status_code,200)
        body=response.json()
        self.assertEqual(body["status"],"NO_GO")
        self.assertEqual(body["reason_code"],"dated_universe_snapshot_unavailable")
        self.assertFalse(body["signals_generated"])
        self.assertIsNone(body["trades"])
        self.assertIsNone(body["metrics"])
        self.assertFalse(body["live_execution_authorized"])

    def test_multi_asset_backtest_rejects_excess_exposure(self):
        response=TestClient(app).post("/portfolio-backtest",json={"mic":"XPAR","start":"2026-01-02","end":"2026-01-30","max_positions":5,"max_position_weight":0.3})
        self.assertEqual(response.status_code,422)

    def test_multi_asset_backtest_reports_unconfigured_snapshot_registry(self):
        sessions=[SimpleNamespace(day=date(2026,1,2)),SimpleNamespace(day=date(2026,1,5))]
        with patch.dict(os.environ,{},clear=True), \
             patch("quantedge.api.exchange_sessions",return_value=sessions):
            body=portfolio_backtest(PortfolioBacktestRequest(
                mic="XNAS",start=date(2026,1,2),end=date(2026,1,5)))
        self.assertEqual(body["reason_code"],"dated_universe_snapshot_unavailable")
        self.assertIn("not configured",body["detail"])
        self.assertFalse(body["signals_generated"])
        self.assertIsNone(body["metrics"])

    def test_multi_asset_backtest_never_claims_go_with_membership_only(self):
        sessions=[SimpleNamespace(day=date(2026,1,2)),SimpleNamespace(day=date(2026,1,5))]
        verified={session.day:{"members":({"instrument_id":"abc"},)} for session in sessions}
        with patch("quantedge.api.exchange_sessions",return_value=sessions), \
             patch("quantedge.api.load_approved_series",return_value=verified):
            body=portfolio_backtest(PortfolioBacktestRequest(
                mic="XNAS",start=date(2026,1,2),end=date(2026,1,5)))
        self.assertEqual(body["status"],"NO_GO")
        self.assertEqual(body["reason_code"],"point_in_time_signal_replay_unavailable")
        self.assertFalse(body["signals_generated"])
        self.assertIsNone(body["trades"])
        self.assertFalse(body["paper_eligible"])

    def test_observed_research_route_keeps_unverified_source_out_of_paper(self):
        now=datetime.now(timezone.utc)
        end=now.date()-timedelta(days=1)
        session=SimpleNamespace(day=end,cutoff=now-timedelta(hours=2),
                                closes_at=now-timedelta(hours=3))
        report={"source":"MKD_MIXED_RESEARCH", "ranked":[],
                "rejected":[{"reason_code":"history_incomplete"}],
                "unique_candidates":1, "scanner_mode":"MKD_UNVERIFIED_RESEARCH_ONLY",
                "certified":False, "backtest_eligible":False,
                "paper_eligible":False, "research_only":True}
        with patch.dict(os.environ,{"MKD_DSN":"postgresql://test"}), \
             patch("quantedge.api.exchange_sessions",return_value=[session]), \
             patch("psycopg.connect") as connect, \
             patch("quantedge.scanner.scan_observed",return_value=report) as scanner:
            db=connect.return_value
            db.__enter__.return_value=db
            db.cursor.return_value.__enter__.return_value.fetchall.return_value=[
                (uuid4(),"yahoo","EUR")]
            response=TestClient(app).post("/research-scan",json={"mic":"XPAR"})
        self.assertEqual(response.status_code,200,response.text)
        body=response.json()
        self.assertEqual(body["scanner_mode"],"MKD_UNVERIFIED_RESEARCH_ONLY")
        self.assertFalse(body["certified"])
        self.assertFalse(body["backtest_eligible"])
        self.assertFalse(body["paper_eligible"])
        self.assertTrue(body["research_only"])
        self.assertTrue(db.read_only)
        self.assertIn("default_transaction_read_only=on",connect.call_args.kwargs["options"])
        statement=db.cursor.return_value.__enter__.return_value.execute.call_args.args[0]
        self.assertIn("i.asset_type IN ('equity','stock')",statement)
        self.assertEqual(scanner.call_args.kwargs["calendar_name"],"XPAR")

    def test_scan_market_universe_is_current_active_eur_usd_yahoo_equities_read_only(self):
        rows=[("XAMS",33,33),("XATH",10,10),("XNAS",159,160)]
        with patch.dict(os.environ,{"MKD_DSN":"postgresql://test"}), patch("psycopg.connect") as connect:
            db=connect.return_value
            db.__enter__.return_value=db
            db.cursor.return_value.__enter__.return_value.fetchall.return_value=rows
            body=scan_markets()
        self.assertTrue(db.read_only)
        self.assertIn("default_transaction_read_only=on",connect.call_args.kwargs["options"])
        statement=db.cursor.return_value.__enter__.return_value.execute.call_args.args[0]
        self.assertIn("i.status='active'",statement)
        self.assertIn("i.asset_type IN ('equity','stock')",statement)
        self.assertIn("x.currency IN ('EUR','USD')",statement)
        self.assertEqual(body["scope"],"active_yahoo_equities_EUR_USD")
        self.assertEqual([item["mic"] for item in body["markets"]],["XAMS","XATH","XNAS"])
        self.assertEqual(body["active_market_instruments"],202)
        self.assertEqual(body["active_scan_candidates"],203)
        self.assertEqual(body["markets"][2]["active_scan_candidates"],160)

    def test_scan_market_universe_fails_closed_when_empty(self):
        with patch.dict(os.environ,{"MKD_DSN":"postgresql://test"}), patch("psycopg.connect") as connect:
            db=connect.return_value
            db.__enter__.return_value=db
            db.cursor.return_value.__enter__.return_value.fetchall.return_value=[]
            with self.assertRaises(HTTPException) as raised:
                scan_markets()
        self.assertEqual(raised.exception.status_code,503)

    def test_scanner_route_uses_read_only_mkd_and_returns_blocked_report(self):
        now=datetime.now(timezone.utc)
        day=now.date()
        session=SimpleNamespace(day=day,cutoff=now-timedelta(minutes=1),
                                closes_at=now-timedelta(hours=2))
        report={"ranked":[],"rejected":[{"reason_code":"data_quality","quality_status":"staged_unverified"}],
                "unique_candidates":1,"source":"MKD_QUALIFIED_HISTORY","paper_eligible":False}
        with patch.dict(os.environ,{"MKD_DSN":"postgresql://test"}), \
             patch("quantedge.api.exchange_sessions",return_value=[session]), \
             patch("psycopg.connect") as connect, \
             patch("quantedge.scanner.scan",return_value=report) as scanner:
            db=connect.return_value
            db.__enter__.return_value=db
            db.cursor.return_value.__enter__.return_value.fetchall.return_value=[(uuid4(),"yahoo","EUR")]
            body=daily_scan(ScanRequest(mic="XPAR"))
        self.assertEqual(body["scanner_mode"],"MKD_QUALIFIED_ONLY")
        self.assertEqual(body["end"],day.isoformat())
        self.assertFalse(body["paper_eligible"])
        self.assertEqual(body["ranked"],[])
        self.assertEqual(body["rejected"][0]["quality_status"],"staged_unverified")
        self.assertTrue(db.read_only)
        self.assertTrue(db.isolation_level)
        self.assertIn("default_transaction_read_only=on",connect.call_args.kwargs["options"])
        statement=db.cursor.return_value.__enter__.return_value.execute.call_args.args[0]
        self.assertIn("i.status='active'",statement)
        self.assertIn("i.asset_type IN ('equity','stock')",statement)
        scanner.assert_called_once()
        self.assertEqual(scanner.call_args.kwargs["end"],day)
