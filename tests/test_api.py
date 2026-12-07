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
