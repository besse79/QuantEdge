from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import os
from pathlib import Path

from fastapi.testclient import TestClient

from quantedge.api import app
from quantedge.v2.benchmark import Table, check_window, verify_missing, review, FIELDS


class Bridge(TestCase):
    def setUp(self):
        self.target = "2025-10-24"
        self.rows = {f"2025-10-{day}": dict(open=2, high=3, low=1, close=2, volume=10)
                     for day in (22, 23, 24, 27, 28)}
        self.primary = {k: dict(v) for k, v in self.rows.items() if k != self.target}

    def test_calendar_and_precision(self):
        key = min(self.rows)
        self.primary[key]["close"] = "2.000009"
        check_window(self.primary, self.rows, self.target)
        for override in (dict(close="2.00001"), dict(volume=11), dict(volume="10.1"),
                         dict(low=3), dict(high="NaN")):
            with patch.dict(self.primary[key], override):
                self.assertRaises(ValueError, check_window, self.primary, self.rows, self.target)
        self.assertRaises(ValueError, check_window, self.rows, self.rows, self.target)
        self.assertRaises(ValueError, check_window, self.primary, self.rows, key)
        del self.primary[key]
        self.assertRaises(ValueError, check_window, self.primary, self.rows, self.target)

    def test_compact_volume(self):
        html = ('<tr><td>Friday, October 24, 2025</td><td>2</td><td>3</td>'
                '<td>1</td><td>2</td><td><span>10,022</span>'
                '<span class="mod-ui-hide-medium-above">10k</span></td></tr>')
        parser = Table()
        parser.feed(html)
        self.assertEqual(parser.rows[self.target]["volume"], 10022)
        self.assertRaises(ValueError, parser.feed, html)

    def test_partial_primary_bar_is_never_replaced(self):
        quote = dict.fromkeys(FIELDS, [None])
        meta = dict(symbol="EXSA.DE", exchangeName="GER", currency="EUR",
                    exchangeTimezoneName="Europe/Berlin")
        result = dict(meta=meta, timestamp=[1761292800], indicators=dict(quote=[quote]))
        doc = dict(chart=dict(result=[result]))
        self.assertEqual(verify_missing(doc, self.target), {})
        with patch.dict(meta, currency="USD"):
            self.assertRaises(ValueError, verify_missing, doc, self.target)
        quote["open"] = [2]
        self.assertRaises(ValueError, verify_missing, doc, self.target)

    def test_no_client_archive(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ, QE_V2_BENCHMARK_DIR=tmp):
            client = TestClient(app)
            self.assertEqual(client.get("/v2/benchmark").status_code, 503)
            self.assertEqual(client.post("/v2/benchmark").status_code, 405)
            root = Path(tmp)
            (root / "current.sha256").write_text("../test")
            self.assertRaises(ValueError, review, root)
            (root / "current.sha256").write_text("a"*64)
            (root / ("a"*64)).write_bytes(b"{}")
            self.assertRaises(ValueError, review, root)
