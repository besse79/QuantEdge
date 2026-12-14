from decimal import Decimal as D
from unittest import TestCase

from quantedge.v2.opening_risk import confirmation_block


class OpeningRisk(TestCase):
    def risk(
        self,
        *,
        balances=None,
        price="99.50",
        qty="1",
        marks=None,
        cash=500,
        funds=500,
        side="BUY",
    ):
        book = dict(
            cash=cash,
            positions=[
                dict(instrument_id=k, quantity=v) for k, v in (balances or {}).items()
            ],
        )
        order = dict(instrument_id="A", quantity=qty, side=side)
        return confirmation_block(book, order, price, D(".50"), marks or {}, D(funds))

    def test_no_proceeds_or_borrowing(self):
        self.assertIsNone(self.risk())
        self.assertEqual(self.risk(price="99.51"), "EXPOSURE")
        self.assertEqual(self.risk(funds=20), "UNCONFIRMED_PROCEEDS")
        self.assertEqual(self.risk(cash=90), "CAPITAL")
        self.assertEqual(
            self.risk(balances=dict.fromkeys("BCDEF", 1)), "POSITION_LIMIT"
        )

    def test_marks(self):
        self.assertEqual(self.risk(balances={"B": 1}, cash=400), "EXPOSURE")
        self.assertIsNone(self.risk(balances={"B": 1}, cash=400, marks={"B": D(100)}))
        self.assertEqual(self.risk(balances={"A": "0.5"}, cash=450), "EXPOSURE")
        self.assertEqual(self.risk(balances={"A": "0.5"}, side="SELL"), "SHORT")
        self.assertIsNone(self.risk(balances={"A": "0.5"}, side="SELL", qty=".5"))
        self.assertRaises(ValueError, self.risk, qty="NaN")

    def test_integer_budget_includes_fee_before_submission(self):
        from quantedge.reallocation import rebalance
        from uuid import uuid4

        key = str(uuid4())
        orders = rebalance(
            dict(cash=500, positions=[]),
            [dict(instrument_id=key, paper_simulation_candidate=True,
                  paper_eligible=False, research_candidate=True, momentum=1)],
            {key: 50}, session="test", fee="0.50", simulation_only=True,
            use_sale_proceeds=False,
        )
        self.assertEqual(orders[0]["quantity"], 1)

    def test_batch_uses_prior_fills_but_not_future_prices(self):
        from unittest.mock import MagicMock
        from quantedge.v2.opening_risk import observe_batch

        conn = MagicMock()
        conn.cursor.return_value.__enter__.return_value.fetchone.return_value = None
        book = dict(cash=D(500), positions=[])
        orders = [
            (dict(order_id=key, instrument_id=key, side="BUY", quantity=1,
                  execution_session="2026-01-02"),
             dict(open_eur=99, execution_at="2026-01-02T08:00:00Z"))
            for key in "ABCDE"
        ]

        def confirm(_, key, observation, fee):
            book["cash"] -= observation["open_eur"] + fee
            book["positions"].append(dict(instrument_id=key, quantity=1))
            return "recorded"

        filled = observe_batch(conn, orders, D("0.50"), snapshot=lambda _: book,
                               confirm=confirm, cancel=self.fail)
        self.assertEqual(filled, list("ABCDE"))
        self.assertEqual(book["cash"], D("2.50"))
