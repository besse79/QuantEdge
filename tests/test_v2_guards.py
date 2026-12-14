import unittest as u
from datetime import date

from quantedge.v2.guards import (
    D,
    Proof,
    budget,
    exchange_sessions,
    opening,
    qualify,
    rank,
)


class Test(u.TestCase):
    def setUp(self):
        self.book = dict(positions=[], cash="500")
        self.fee = D(".50")
        self.prices = {str(i): D("10") for i in range(10)}
        self.rows = [
            dict(
                id=str(i),
                sector="B",
                mic="XPAR" if i % 2 else "XNYS",
                currency="EUR" if i % 2 else "USD",
                score=9 - i,
                upper=9 - i,
                data=[],
                strategy=[],
                status=["RESEARCH", "PAPER_PROSPECTIVE"],
            )
            for i in range(8)
        ]
        self.members = {r["id"]: dict(r) for r in self.rows}

    def report(self, **params):
        return rank(
            self.members,
            self.rows,
            manifest=True,
            benchmarks={"XPAR": True, "XNYS": True},
            book=self.book,
            **params,
        )

    def order(self, i, qty="2", side="BUY"):
        return dict(event_id=str(i), instrument_id=str(i), side=side, quantity=D(qty))

    def gate(self, *orders):
        return budget(self.book, orders, self.prices, self.fee)

    def test_duplicates(self):
        with self.assertRaises(ValueError):
            self.gate(self.order(1), self.order(1))
        self.book["positions"] = [dict(instrument_id="1", quantity="1")] * 2
        with self.assertRaises(ValueError):
            self.gate(self.order(2))

    def test_cash_pool(self):
        self.book.update(cash=30, positions=[dict(instrument_id="9", quantity=10)])
        self.assertEqual(
            self.gate(self.order(1), self.order(2), self.order(9, "10", "SELL")),
            "AGGREGATE_CAPITAL",
        )

    def test_slots(self):
        self.book["positions"] = [
            dict(instrument_id=str(i), quantity=1) for i in range(4)
        ]
        self.assertEqual(self.gate(self.order(8), self.order(9)), "AWAIT_SALE")

    def test_integrity(self):
        for v in ["NaN", "-1", "1.0000001", "0"]:
            with self.assertRaises(ValueError):
                self.gate(self.order(0, v))
        self.assertEqual(self.gate(self.order(0, "1", "SELL")), "SHORT")
        self.assertEqual(self.gate(self.order(0, "9.950001")), "EXPOSURE")
        self.assertIsNone(self.gate(self.order(0, "9.950000")))

    def test_pending(self):
        self.book["pending_orders"] = [dict(instrument_id="unknown")]
        self.assertIn("EXPOSED_EXCLUSION", self.report()["global_blocks"])

    def test_tied(self):
        self.rows[5]["score"] = 5
        self.assertIn("TIED_CUTOFF", self.report()["global_blocks"])

    def test_adversary(self):
        self.rows[0].update(data=["NOT_AVAILABLE"], upper=None)
        self.assertIn("RANK_UNCERTAIN", self.report()["global_blocks"])

    def test_history(self):
        self.assertEqual(self.report(historical=True)["individual"], 0)
        self.assertEqual(self.report()["individual"], 8)

    def test_reference(self):
        self.rows[-1]["sector"] = "C"
        with self.assertRaises(ValueError):
            self.report()

    def test_venue(self):
        sessions = exchange_sessions("XPAR", date(2026, 10, 30), date(2026, 11, 3))
        first, nxt, late = sessions

        def verify(sub=first.cutoff, s=nxt, ts=nxt.cutoff):
            opening("XPAR", first.day, sub, s, ts, nxt.cutoff)

        verify()
        for kw in [
            dict(sub=nxt.opens_at),
            dict(ts=nxt.opens_at),
            dict(s=late),
            dict(ts=late.cutoff),
        ]:
            with self.assertRaises(ValueError):
                verify(**kw)

    def test_missing_price(self):
        ss = exchange_sessions("XPAR", date(2025, 9, 1), date(2026, 11, 3))
        bars = [
            dict(
                id="1",
                currency="EUR",
                mic="XPAR",
                day=str(s.day),
                open=1,
                low=1,
                high=1,
                close=1,
                volume=1,
                digest="e" * 64,
                provider="fixture",
                seen=s.cutoff.isoformat(),
            )
            for s in ss
        ]

        def review():
            return qualify(
                self.rows[1],
                ss,
                bars,
                ss[-1].cutoff.isoformat(),
                Proof(True, True, True, True, True, bounds=("1", "2")),
            )

        bars.pop(-3)
        self.assertIsNone(review()["upper"])
        bars[-1]["seen"] = ss[-1].opens_at.isoformat()
        with self.assertRaises(ValueError):
            review()
