import unittest
from fastapi.testclient import TestClient
from quantedge.api import app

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
