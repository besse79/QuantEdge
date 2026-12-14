import json
import os
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from quantedge.api import app
from quantedge.v2.admission import evaluate


class ReadOnly(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.dict(os.environ, QE_V2_REVIEW_DIR=tmp.name))
        self.client = TestClient(app)
        self.path = "/v2/admission"
        row = dict(
            id=str(uuid4()),
            sector="a",
            currency="EUR",
            mic="XPAR",
            score=0.13,
            data=["BASIS"],
            status=["RESEARCH"],
            strategy=[],
            upper=None,
        )
        self.report = evaluate([row["id"]], [row], manifest=False, benchmarks={})
        self.report.update(
            source="a" * 64,
            as_of="2025-01-02",
            gate_checked_at="2025-01-03T00:00:00Z",
            checked_at="2025-01-03T00:00:01Z",
        )

    def publish(self):
        body = json.dumps(self.report).encode()
        digest = sha256(body).hexdigest()
        path = self.root / (digest + ".json")
        path.write_bytes(body)
        (self.root / "current.sha256").write_text(digest)
        return path

    def test_view(self):
        self.publish()
        result = self.client.get(self.path).json()
        self.assertEqual(result["studied"], 1)
        self.assertFalse(result["execution_authorized"])
        self.assertNotIn("NO_PIT", result["exclusions"])
        self.assertEqual(
            self.client.get(self.path + "?historical=true").json()["exclusions"][
                "NO_PIT"
            ],
            1,
        )
        self.assertEqual(self.client.post(self.path).status_code, 405)

    def test_corruption(self):
        self.assertEqual(self.client.get(self.path).status_code, 503)
        self.publish().write_bytes(b"{}")
        self.assertEqual(self.client.get(self.path).status_code, 503)
        for key, value in [
            ("checked_at", "2099-12-01T22:00:00Z"),
            ("coverage", {}),
            ("execution_authorized", True),
            ("rows", self.report["rows"] * 2),
        ]:
            with patch.dict(self.report, {key: value}):
                self.publish()
                self.assertEqual(self.client.get(self.path).status_code, 503)

    def test_action_review_is_read_only(self):
        with patch.dict(os.environ, clear=True):
            self.assertEqual(self.client.get("/v2/corporate-actions").status_code, 503)
        self.assertEqual(self.client.post("/v2/corporate-actions").status_code, 405)

    def test_scheduled_receipt(self):
        self.publish()
        self.assertNotIn("instruments", self.client.get(self.path).json())
        timestamp = "2025-01-04T00:00:00Z"
        receipt = dict(
            authorized=False, manifest_verified=False, checked_at=timestamp,
            reference=self.report["as_of"], reference_sha256=self.report["source"],
            markets={"XPAR EUR": {"expected": 1}}, identified=2, excluded=["OTHER"],
            v2=dict(self.report, checked_at=timestamp, gate_checked_at=timestamp),
        )
        self.report["rows"][0].update(symbol="ALPHA", secret="never exposed")
        path = self.root / "scheduled.json"
        path.write_text(json.dumps(receipt))
        data = self.client.get(self.path + "?historical=true&details=true").json()
        self.assertEqual(data["origin"], "scheduled")
        self.assertEqual(data["instruments"][0]["symbol"], "ALPHA")
        self.assertNotIn("secret", data["instruments"][0])
        self.assertIn("NO_PIT", data["instruments"][0]["data"])
        for override in [
            {"identified": 1}, {"markets": {}}, {"authorized": True},
            {"reference_sha256": "b" * 64}, {"v2": self.report},
            {"manifest_verified": True}, {"checked_at": self.report["checked_at"]},
        ]:
            path.write_text(json.dumps(dict(receipt, **override)))
            self.assertEqual(self.client.get(self.path).status_code, 503)
        path.write_bytes(b"{}")
        self.assertEqual(self.client.get(self.path).status_code, 503)
