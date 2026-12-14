import unittest

from quantedge.economics import (
    POLICIES,
    D,
    Policy,
    decision,
    open_batch,
    simulate,
    tariff,
)


class Sequential(unittest.TestCase):
    def order(self, q, cash, goals, prices, other, allowance):
        return open_batch(
            "EUR",
            tariff("EUR", "stress"),
            Policy("s"),
            True,
            D(cash),
            q,
            goals,
            prices,
            other,
            D(allowance),
        )

    def test_no_proceeds(self):
        q = {"a": D(1)}
        cash, allowance, orders, _ = self.order(q, 1, {}, dict(a=D(99)), {}, 1)
        self.assertEqual(allowance, 1)
        _, _, orders, _ = self.order(q, cash, {"b": D(1)}, dict(b=D(10)), {}, allowance)
        self.assertEqual(len(orders), 1)
        self.assertLessEqual(orders[0][1] * D(10) * D("1.001") + D(".5"), D(1))

    def test_no_early_slot(self):
        q = {s: D(1) for s in "abcde"}
        _, _, orders, n = self.order(
            q, 100, {"f": D(1)}, dict.fromkeys("abcdef", D(90)), set(q), 100
        )
        self.assertEqual((n, orders), (1, []))

    def test_no_us_open(self):
        # A future US quote cannot influence the earlier EUR purchase.
        q = {"past": D(1)}

        def fill(future):
            return self.order(
                dict(q),
                400,
                {"e": D(2)},
                dict(e=D(100), past=D(100), future=future),
                {"past", "future"},
                400,
            )

        self.assertEqual(fill(D(1)), fill(D(500)))

    def test_schedule(self):
        for policy in POLICIES:
            if policy.clock == "daily":
                continue

            def picks(score):
                return decision(
                    D(300),
                    {"a": D(1)},
                    {"a": D(10), "b": D(20)},
                    ["b"],
                    dict(a=score, b=0.3),
                    policy,
                    tariff("EUR", "stress"),
                    True,
                    False,
                )[1]

            self.assertEqual(picks(0.1), {"a": 1})
            self.assertEqual(picks(-0.1), {})

    def test_roundtrip(self):
        from datetime import date, timedelta

        class Panel:
            def __init__(self, c):
                self.c = c
                self.a = {c: {}}
                self.days = [
                    str(date(2024, 1, 1) + timedelta(days=i)) for i in range(255)
                ]
                self.idx = {d: i for i, d in enumerate(self.days)}
                self.scores = {
                    i: {c: (0.1 if i == 252 and c == "USD" else -0.1)}
                    for i in range(252, 255)
                }
                self.div = {i: {} for i in self.scores}

            def price(self, *args):
                return D(30)

            def reference(self, *args):
                return 0

        ctx = {c: Panel(c) for c in ["USD", "EUR"]}
        days = ctx["EUR"].days

        def run():
            return simulate(
                ctx,
                days[-3],
                days[-1],
                POLICIES[0],
                False,
                "stress",
                proportional_bps=10,
            )

        out = run()
        self.assertEqual(out["trades"], 2)
        self.assertAlmostEqual(out["net"] * 500, -1 - 0.18 - 0.09 - 0.18)
        self.assertAlmostEqual(out["gross_same_fills"], 0)
        self.assertEqual(out["holding_days"], 1)
        self.assertEqual(out["win_rate"], 0)
        self.assertEqual(out["closed_positions"], 1)
        self.assertEqual(out["entries"], 1)
        self.assertEqual(out["open_net_eur"], 0)
        self.assertAlmostEqual(out["closed_net_eur"], out["net"]*500)
        self.assertEqual(out["roundtrip_win_rate"], 0)
        ctx["USD"].div[254] = {"USD": D("1")}
        with_div = run()
        self.assertEqual(with_div["roundtrip_win_rate"], 1)
        self.assertAlmostEqual(with_div["closed_net_eur"], with_div["net"]*500)
        self.assertEqual(with_div["div"], 3)
        ctx["USD"].scores[252] = {}
        self.assertRaises(ValueError, run)
