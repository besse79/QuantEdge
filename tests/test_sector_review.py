import json
import unittest
from datetime import datetime, timezone, timedelta
from hashlib import sha256
from quantedge.v2.sector_review import supplement
from quantedge.v2.admission import evaluate


class Sectors(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)
        seen = (self.now - timedelta(hours=1)).isoformat()
        member = dict(symbol="AA.AS", mic="XAMS", currency="EUR", isin="NL0000000000")
        self.ref = json.dumps(dict(as_of="2026-01-02", membership_verified=False,
                          markets={"EURONEXT": [dict(member, mkd_candidate="a")]})).encode()
        digest = sha256(self.ref).hexdigest()
        row = dict(member, id="a", data=["SOURCE_NOT_APPROVED"], sector=None, status=["EXCLUDED"],
                   score=None, upper=None, strategy=[])
        report = evaluate(["a"], [row], manifest=False, benchmarks={})
        self.raw = json.dumps(dict(checked_at=seen, authorized=False, manifest_verified=False,
                         reference_sha256=digest, v2=dict(report, checked_at=seen,
                         source=digest, as_of="2026-01-02"))).encode()
        self.obs = dict(member, taxonomy="Onvista", industry="Holdings", observed_at=seen,
                        sha256="a"*64)

    def test_retains_every_other_refusal(self):
        result = supplement(self.raw, self.ref, {"a": self.obs}, at=self.now)["v2"]
        self.assertNotIn("SECTOR_UNKNOWN", result["global_blocks"])
        self.assertIn("BENCHMARK_XAMS", result["global_blocks"])
        self.assertFalse(result["execution_authorized"])
        self.assertEqual(result["rows"][0]["data"], ["SOURCE_NOT_APPROVED"])

    def test_rejects_mismatch_and_unavailable_evidence(self):
        for change in [dict(mic="XBRU"), dict(isin="wrong"), dict(currency="USD"),
                       dict(observed_at=(self.now+timedelta(days=1)).isoformat()),
                       dict(sha256=""), dict(observed_at=(self.now-timedelta(days=15)).isoformat())]:
            with self.assertRaises(ValueError):
                supplement(self.raw, self.ref, {"a": dict(self.obs, **change)}, at=self.now)
