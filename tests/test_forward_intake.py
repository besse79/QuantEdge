import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from quantedge.v2.receipt_pipeline import observation, publish


class Forward(unittest.TestCase):
    def test_midnight(self):
        day = date(2025, 1, 2)
        doc = dict(assembled_at="2025-01-03T00:12:00Z", as_of=str(day),
                   membership_verified=False,
                   provenance={"a":dict(retrieved_utc="2025-01-02T23:59:00Z"),
                               "b":dict(retrieved_utc="2025-01-03T00:10:00Z")})
        decision = datetime(2025,1,3,1,tzinfo=timezone.utc)
        self.assertEqual(observation(doc, day, decision).day, 3)
        with self.assertRaises(ValueError):
            observation(doc, day, decision.replace(hour=0))
        doc["provenance"]["b"]["retrieved_utc"] = decision.isoformat()
        with self.assertRaises(ValueError):
            observation(doc, day, decision)

    def test_no_overwrite(self):
        with TemporaryDirectory() as root:
            p = publish(Path(root), {})
            self.assertEqual(p, publish(Path(root), {}))
            p.chmod(0o600)
            p.write_text("changed")
            with self.assertRaises(ValueError):
                publish(Path(root), {})
