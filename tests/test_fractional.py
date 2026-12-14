from unittest import TestCase
from decimal import Decimal as D
from uuid import uuid4
from quantedge.paper_ledger import calculate_cash
from quantedge.reallocation import rebalance
from test_portfolio_backtest import (
    rows,
    SignalSnapshot,
    run_portfolio_backtest,
    datetime,
    date,
)


class Fractional(TestCase):
    def test_roundtrip(self):
        bars = {
            "A": rows("A", [210, 210, 214], [210, 212, 214]),
            "B": rows("B", [20] * 3, [20] * 3),
        }
        signals = [
            SignalSnapshot(
                date(2026, 1, day),
                datetime.fromisoformat("2026-01-0%dT17:30:00+00:00" % day),
                {"A": v, "B": -0.1},
            )
            for day, v in [(2, 0.25), (5, -0.1)]
        ]

        def run(flag):
            return run_portfolio_backtest(
                bars,
                signals,
                as_of=datetime.fromisoformat("2026-01-07T00:00:00+00:00"),
                fee_per_order=0.5,
                slippage_bps=10,
                fractional=flag,
            )

        self.assertFalse(run(False)["trades"])
        result = run(True)
        buy, sell = result["trades"]
        self.assertTrue(0 < buy.quantity == sell.quantity < 1)
        self.assertLessEqual(D(str(buy.price_eur)) * buy.quantity + D(".5"), 100)
        self.assertAlmostEqual(
            result["metrics"]["final_equity_eur"],
            499 + (sell.price_eur - buy.price_eur) * float(buy.quantity),
        )
        self.assertRaises(ValueError, run, "false")

    def test_sizing(self):
        iid = str(uuid4())
        row = dict(
            instrument_id=iid,
            research_candidate=True,
            paper_eligible=False,
            paper_simulation_candidate=True,
            momentum=1,
        )
        orders = rebalance(
            dict(cash="500", positions=[]),
            [row],
            {iid: 210},
            session="2026-01-02",
            fee=".5",
            simulation_only=True,
            fractional=True,
        )
        self.assertEqual(orders[0]["quantity"], D(".473809"))

    def test_cash(self):
        for qty in (True, D("0.0000001"), D("NaN"), 0.2):
            self.assertRaises(ValueError, calculate_cash, 500, 0, "BUY", qty, 210, 0.5)
        q = D(".473809")
        paid = calculate_cash(500, 0, "BUY", q, 210, 0.5)
        self.assertEqual(calculate_cash(paid, q, "SELL", q, 210, 0.5), 499)


class Migration(TestCase):
    def test_legacy_and_repeat(self):
        import os
        import psycopg
        from pathlib import Path
        from quantedge.paper_ledger import initialize, require_fractional_schema

        if not os.getenv("QE_TEST_PAPER_DSN"):
            self.skipTest("disposable PostgreSQL required")
        sql = (
            Path(__file__).parents[1] / "scripts/migrations/fractional.sql"
        ).read_text()
        with psycopg.connect(os.environ["QE_TEST_PAPER_DSN"]) as db:
            initialize(db)
            db.execute("TRUNCATE qe_paper_trade,qe_paper_pending_order")
            db.execute("ALTER TABLE qe_paper_trade ALTER COLUMN quantity TYPE bigint")
            with db.cursor() as c:
                self.assertRaises(ValueError, require_fractional_schema, c, D("1.1"))
            db.commit()
            db.autocommit = True
            db.execute(sql)
            db.execute(sql)
            with db.cursor() as c:
                require_fractional_schema(c, D("1.1"))
