import unittest
from datetime import date
from decimal import Decimal as D

from quantedge.calendar import exchange_sessions
from quantedge.v2.admission import Proof, assess, composite, construct, evaluate, risk

days = [
    str(s.day) for s in exchange_sessions("XPAR", date(2025, 9, 1), date(2026, 12, 11))
][-253:]
now = "2026-12-11T22:00:00Z"
member = dict(id="A", mic="XPAR", currency="EUR", sector="S")
bars = [
    dict(
        member,
        day=d,
        provider="fixture",
        digest="a" * 64,
        open=i + 1,
        high=i + 1,
        low=i + 1,
        close=i + 1,
        volume=100,
        seen=d + "T19:00:00Z",
        published_at=d + "T18:00:00Z",
    )
    for i, d in enumerate(days)
]
proof = Proof(True, True, True, True, True, True, True)


def qualify(bs=bars, p=proof):
    return assess(member, days, bs, now, p)


def universe():
    return [
        dict(
            qualify(),
            id=str(i),
            score=i + 1,
            upper=i + 1,
            sector=str(i % 4),
            mic="XPAR" if i % 2 else "XNYS",
            currency="EUR" if i % 2 else "USD",
        )
        for i in range(25)
    ]


def run(rows, **kw):
    opts = dict(manifest=True, benchmarks={"XPAR": True, "XNYS": True})
    return evaluate([str(i) for i in range(25)], rows, **(opts | kw))


class Tests(unittest.TestCase):
    def test_prospective(self):
        a = qualify(p=Proof(True, True, True, True, True))
        self.assertIn("PAPER_PROSPECTIVE", a["status"])
        self.assertNotIn("PIT", a["status"])
        self.assertIn("PIT", qualify()["status"])

    def test_cases(self):
        for k, v in [
            ("volume", -1),
            ("currency", "USD"),
            ("close", "NaN"),
            ("seen", "2027-01-01T00:00:00Z"),
            ("published_at", now),
            ("digest", ""),
            ("mic", "XAMS"),
            ("day", days[-2]),
        ]:
            with self.subTest(k=k):
                self.assertTrue(qualify(bars[:-1] + [dict(bars[-1], **{k: v})])["data"])

    def test_short(self):
        for b in ([], bars[1:], bars[:-1]):
            self.assertIn("EXCLUDED", qualify(b)["status"])

    def test_partition(self):
        r = universe()
        self.assertRaises(ValueError, run, r[:-1])
        self.assertRaises(ValueError, run, r[:-1] + [r[0]])
        self.assertEqual(
            len([v for v in run(r)["rows"] if v["signal"] == "SIGNAL_ELIGIBLE"]), 5
        )
        self.assertIn("UNAPPROVED_MEMBERSHIP", run(r, manifest=False)["global_blocks"])
        self.assertIn("BENCHMARK_XPAR", run(r, benchmarks={})["global_blocks"])

    def test_bound(self):
        r = universe()
        z = qualify(
            bars[:20] + bars[21:],
            Proof(True, True, True, True, True, bounds=("12", "1")),
        )
        r[0] = dict(z, id="0", sector="0")
        v = run(r)
        self.assertTrue(v["ranks"]["5"]["stable"])
        self.assertFalse(v["ranks"]["20"]["stable"])
        self.assertFalse(v["execution_authorized"])
        self.assertIn("EXPOSED_EXCLUSION", run(r, pending=["0"])["global_blocks"])
        self.assertIn("RANK_UNCERTAIN", run(r, historical=True)["global_blocks"])
        for b in (21, 22, None):
            r[0]["upper"] = b
            self.assertIn("RANK_UNCERTAIN", run(r)["global_blocks"])

    def test_strata(self):
        r = universe()
        r[0].update(sector="other", data=["MISSING"], upper=0)
        self.assertIn("UNREPRESENTED_STRATUM", run(r)["global_blocks"])

    def test_risk(self):
        b = dict(cash="500", positions=[])
        o = dict(instrument_id="1", quantity="1.000001", side="BUY")
        self.assertEqual(risk(b, o, {"1": D(100)}, D(0)), "EXPOSURE")
        self.assertEqual(risk(b, o, {"1": D(600)}, D(0)), "CAPITAL")
        self.assertEqual(risk(b, dict(o, side="SELL"), {"1": D(100)}, D(0)), "SHORT")
        self.assertRaises(
            ValueError, risk, b, dict(o, quantity="1.0000001"), {"1": D(100)}, D(0)
        )
        self.assertEqual(
            construct(run(universe(), manifest=False), b, {}, now, D(0)),
            ([], ["DATA_BLOCK"]),
        )

    def test_conflicts(self):
        a = bars[:5]
        p = a[:2] + a[3:]
        cal = days[:5]
        for k, v in [
            ("close", 3),
            ("volume", 99),
            ("mic", "XAMS"),
            ("currency", "GBP"),
            ("day", days[9]),
            ("seen", "2027-01-01T00:00:00Z"),
            ("id", "B"),
            ("basis", "adjusted"),
        ]:
            with self.subTest(k=k):
                self.assertRaises(
                    ValueError,
                    composite,
                    [dict(x, basis="raw") for x in p],
                    [
                        dict(dict(x, basis="raw"), **({k: v} if i == 0 else {}))
                        for i, x in enumerate(a)
                    ],
                    cal,
                    dict(member, basis="raw"),
                    now,
                )
        self.assertRaises(ValueError, composite, p, a[1:], cal, member, now)
        self.assertRaises(ValueError, composite, p + p, a, cal, member, now)
