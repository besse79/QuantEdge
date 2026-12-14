import unittest
from hashlib import sha256

from test_v2_registry import DOC, event

from quantedge.v2.actions import prepare
from quantedge.v2.registry import coverage


class Window(unittest.TestCase):
    def setUp(self):
        self.member = dict(id="A", currency="USD", mic="XNYS")
        self.rows = [
            dict(
                self.member,
                day="2026-12-" + d,
                open=p,
                high=p,
                low=p,
                close=p,
                volume=200,
                seen="2026-12-11T21:40:00Z",
                digest="a" * 64,
            )
            for d, p in [("09", 100), ("10", 50), ("11", 52)]
        ]
        self.at = "2026-12-11T23:00:00Z"
        self.events = [event("split", numerator=2)]
        self.docs = {sha256(DOC).hexdigest(): DOC}

    def apply(self, **changes):
        args = ("A", "2026-12-09", "2026-12-11", self.at)
        now = "2026-12-11T22:00:00Z"
        cert = dict(
            instrument="A",
            start=args[1],
            end=args[2],
            observed_at=now,
            available_at=now,
            zone="America/New_York",
            source="fixture",
            identity_verified=True,
            verified=True,
            basis_verified=True,
            mic="XNYS",
            currency="USD",
            manifest_sha256=coverage(self.events, *args)["manifest_sha256"],
            basis="raw",
            bar_sources=["a" * 64],
        )
        cert.update(changes)
        return prepare(
            self.rows,
            self.member,
            self.events,
            self.at,
            certificate=cert,
            documents=self.docs,
        )

    def test_once(self):
        cv, prepared, _ = self.apply()
        self.assertTrue(cv["complete"])
        self.assertEqual(prepared[0]["close"], "50")
        self.assertEqual(self.rows[0]["close"], 100)
        self.rows = prepared
        with self.assertRaises(ValueError):
            self.apply()

    def test_normalized(self):
        self.events[0]["basis"] = "split_normalized"
        self.assertFalse(self.apply()[0]["complete"])
        self.assertEqual(self.apply(basis="split_normalized")[1][0]["close"], "100")

    def test_cash(self):
        self.events = [event()]
        _, prices, rights = self.apply()
        self.assertEqual((prices[0]["close"], len(rights)), ("100", 1))
        self.assertFalse(self.apply(basis="total_return")[0]["complete"])

    def test_revision(self):
        for ch in [
            dict(mic="XPAR"),
            dict(bar_sources=["b" * 64]),
            dict(observed_at="2026-12-11T19:00Z"),
            dict(manifest_sha256="e" * 64),
        ]:
            self.assertFalse(self.apply(**ch)[0]["complete"])
        self.docs.clear()
        self.assertIn("DOCUMENT_MISMATCH", self.apply()[0]["reasons"])

    def test_spin(self):
        self.events = [event("spinoff")]
        self.assertIn(
            "COMPLEX_LINEAGE_REQUIRES_RECONCILIATION", self.apply()[0]["reasons"]
        )

    def test_absence(self):
        self.events = []
        self.assertTrue(self.apply()[0]["complete"])
        self.assertFalse(prepare(self.rows, self.member, [], self.at)[0]["complete"])


if __name__ == "__main__":
    unittest.main()
