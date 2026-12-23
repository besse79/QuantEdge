from datetime import datetime, timezone
from hashlib import sha256
import gzip
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from quantedge.v2.observed_actions import ingest


class Observations(unittest.TestCase):
    def test_duplicates_chronology_and_atomicity(self):
        db = sqlite3.connect(":memory:")
        cutoff = datetime(2026, 12, 23, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as root:
            def save(uid, day, value, omit=False):
                folder = Path(root, day)
                folder.mkdir(exist_ok=True)
                payload = dict(date=1797858000, amount=value)
                raw = json.dumps(dict(chart=dict(result=[dict(
                    meta=dict(symbol=uid, currency="USD", exchangeTimezoneName="UTC"),
                    events=dict(dividends={"event": payload}))]))).encode()
                meta = dict(provider="yahoo", symbol=uid, instrument_id=uid, mic="XNYS",
                            currency="USD", observed_at=day+"T15:00:00+00:00", complete=False,
                            paper_eligible=False, sha256=sha256(raw).hexdigest(),
                            events=[] if omit else [dict(kind="dividends", provider_key="event",
                                                       effective_date="2026-12-21", values=payload)])
                (folder/(uid+".json")).write_text(json.dumps(meta))
                (folder/(uid+".json.gz")).write_bytes(gzip.compress(raw))
                return folder
            first = save("X", "2026-12-21", 1)
            self.assertEqual(ingest(db, first, cutoff)["counts"]["dividends"], 1)
            self.assertEqual(ingest(db, first, cutoff)["counts"]["duplicates"], 1)
            second = save("X", "2026-12-22", 2)
            save("Y", "2026-12-22", 1, True)
            with self.assertRaises(ValueError):
                ingest(db, second, cutoff)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM lead").fetchone()[0], 1)
            save("Y", "2026-12-22", 1)
            self.assertEqual(ingest(db, second, cutoff)["counts"]["revised"], 1)
            save("X", "2026-12-22", 3)
            with self.assertRaises(ValueError):
                ingest(db, second, cutoff)
