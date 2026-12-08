import unittest
import os
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4
from fastapi.testclient import TestClient
from quantedge.api import app, daily_scan, ScanRequest
from quantedge.api import PortfolioBacktestRequest, portfolio_backtest

class APITests(unittest.TestCase):
    def test_health(self):
        self.assertEqual(TestClient(app).get("/health").json()["mode"], "research_only")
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
        scanner.assert_called_once()
        self.assertEqual(scanner.call_args.kwargs["end"],day)
