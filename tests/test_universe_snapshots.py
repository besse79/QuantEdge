import hashlib
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from quantedge.universe_snapshots import load_approved_series


class UniverseSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.directory = self.root / "snapshots"
        self.directory.mkdir()
        self.approvals = self.root / "approvals.json"
        self.days = (date(2026, 12, 1), date(2026, 12, 2))

    def write_snapshot(self, day, *, mic="XNAS", members=None):
        doc = {
            "schema_version": 1,
            "as_of": day.isoformat(),
            "mic": mic,
            "source_url": "https://example.test/constituents.csv",
            "source_sha256": "a" * 64,
            "members": members or [{"instrument_id": "11111111-1111-4111-8111-111111111111",
                                     "symbol": "ABC", "mic": mic, "currency": "USD"}],
        }
        path = self.directory / mic
        path.mkdir(exist_ok=True)
        target = path / f"{day.isoformat()}.json"
        raw = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
        target.write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()

    def approve(self, hashes):
        self.approvals.write_text(json.dumps({"XNAS": hashes}), encoding="utf-8")

    def test_exact_approved_session_series_loads(self):
        hashes = {day.isoformat(): self.write_snapshot(day) for day in self.days}
        self.approve(hashes)
        series = load_approved_series(self.directory, self.approvals, mic="XNAS", sessions=self.days)
        self.assertEqual(tuple(series), self.days)
        self.assertEqual(series[self.days[0]]["members"][0]["symbol"], "ABC")

    def test_missing_session_fails_closed(self):
        hashes = {self.days[0].isoformat(): self.write_snapshot(self.days[0])}
        self.approve(hashes)
        with self.assertRaisesRegex(FileNotFoundError, "2026-12-02"):
            load_approved_series(self.directory, self.approvals, mic="XNAS", sessions=self.days)

    def test_unapproved_or_changed_snapshot_fails_closed(self):
        digest = self.write_snapshot(self.days[0])
        self.approve({self.days[0].isoformat(): "0" * 64})
        with self.assertRaisesRegex(ValueError, "not approved"):
            load_approved_series(self.directory, self.approvals, mic="XNAS", sessions=self.days[:1])
        self.approve({self.days[0].isoformat(): digest})
        path = self.directory / "XNAS" / f"{self.days[0].isoformat()}.json"
        path.write_text(path.read_text() + " ", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "not approved"):
            load_approved_series(self.directory, self.approvals, mic="XNAS", sessions=self.days[:1])

    def test_wrong_market_or_currency_is_rejected(self):
        bad = [{"instrument_id": "11111111-1111-4111-8111-111111111111",
                "symbol": "ABC", "mic": "XLON", "currency": "GBP"}]
        digest = self.write_snapshot(self.days[0], members=bad)
        self.approve({self.days[0].isoformat(): digest})
        with self.assertRaisesRegex(ValueError, "outside EUR/USD"):
            load_approved_series(self.directory, self.approvals, mic="XNAS", sessions=self.days[:1])

    def test_duplicate_member_is_rejected(self):
        member = {"instrument_id": "11111111-1111-4111-8111-111111111111",
                  "symbol": "ABC", "mic": "XNAS", "currency": "USD"}
        digest = self.write_snapshot(self.days[0], members=[member, member])
        self.approve({self.days[0].isoformat(): digest})
        with self.assertRaisesRegex(ValueError, "duplicate"):
            load_approved_series(self.directory, self.approvals, mic="XNAS", sessions=self.days[:1])


if __name__ == "__main__":
    unittest.main()
