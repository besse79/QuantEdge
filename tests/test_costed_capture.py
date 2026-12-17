from datetime import date, timedelta
from decimal import Decimal as D
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import UUID

from quantedge.calendar import exchange_sessions
from quantedge.universe_capture import _canonical
from quantedge.v2.admission import evaluate
from quantedge.v2.costed import estimate
from quantedge.v2.observations import audit, partition, snapshot


class Allocation(TestCase):
    def setUp(self):
        self.day = "2026-12-17"
        self.book = dict(cash="500", positions=[])
        self.rows = [dict(id=str(n), data=[], score=(7-n)/10, upper=None, sector="test",
                          currency="USD" if n%2 else "EUR", mic="XNYS" if n%2 else "XPAR",
                          strategy=[], status=["RESEARCH"]) for n in range(7)]
        self.marks = {str(n): dict(value="19.90", currency="EUR", as_of=self.day) for n in range(7)}

    def compute(self, previous=None, **kw):
        report = evaluate(list(self.marks), self.rows, manifest=True, benchmarks={"XNYS": True, "XPAR": True})
        report["as_of"] = self.day
        return estimate(report, self.book, self.marks, self.day, previous=previous, **kw)

    def test_fractional_costs_both_currencies(self):
        plan = self.compute()
        self.assertFalse(plan["execution_authorized"])
        self.assertEqual(len(plan["changes"]), 5)
        for row in plan["changes"]:
            value = row["quantity"] * D("19.90")
            rate = D(".0015") if int(row["id"])%2 else D(".001")
            self.assertEqual(row["cost_eur"], D(".50") + rate * value)
            self.assertLessEqual(value + row["cost_eur"], 90)
        self.assertGreaterEqual(plan["cash_after_reservations"], 50)
        self.assertEqual(self.compute(previous="2026-12-16")["changes"], [])
        self.assertTrue(all(i["quantity"] % 1 == 0 for i in self.compute(fractional=False)["changes"]))

    def test_no_sale_prefunding_or_slot_reuse(self):
        self.book = dict(cash="0", positions=[dict(instrument_id=str(n), quantity=5) for n in range(2,7)])
        self.rows[6]["score"] = -1
        plan = self.compute(label="daily")
        self.assertTrue(plan["deferred"])
        self.assertEqual({x["side"] for x in plan["changes"]}, {"SELL"})
        self.assertEqual(plan["cash_after_reservations"], 0)

    def test_cap_trim_survives_band_and_clock(self):
        self.book = dict(cash="399", positions=[dict(instrument_id="0", quantity=6)])
        row, = self.compute(previous="2026-12-16")["changes"]
        self.assertEqual(row["side"], "SELL")
        self.assertLess((6-row["quantity"]) * D("19.90"), D("103.680001"))

    def test_blocks_never_become_proposals(self):
        self.rows[5]["score"] = self.rows[4]["score"]
        self.assertEqual(self.compute()["block"], "TIED_CUTOFF")
        self.rows[5]["data"] = ["SOURCE_NOT_APPROVED"]
        self.assertEqual(self.compute()["block"], "DATA_BLOCK")
        self.assertEqual(estimate(dict(state="UNIVERSE_INSUFFICIENT", execution_authorized=False),
                                  self.book, {}, self.day, previous=None)["changes"], [])

    def test_unavailable_price_and_pending(self):
        self.marks["0"]["as_of"] = "2026-12-16"
        self.assertEqual(self.compute()["block"], "EUR_MARK_REQUIRED")
        self.book["pending_orders"] = [dict()]
        self.assertEqual(self.compute()["block"], "PENDING")


class Captures(TestCase):
    def test_no_interpolation(self):
        with TemporaryDirectory() as root:
            a = date(2026,12,11)
            b = date(2026,12,17)
            session = exchange_sessions("XNYS", b, b)[0]
            r = audit(Path(root), a, b, session.cutoff + timedelta(hours=1), "us")
            self.assertEqual(r["missing_sessions"], 20)
            self.assertFalse(r["membership_verified"])
            self.assertEqual(r["unchanged"], 0)

    def test_receipt_digest_and_cutoff(self):
        day = date(2026,12,17)
        s = exchange_sessions("XNYS", day, day)[0]
        m = dict(symbol="US", provider="yahoo", mic="XNYS", currency="USD", instrument_id=str(UUID(int=4)))
        base = dict(query="MKD active yahoo EUR/USD listings v1", members=[m], as_of=str(day), mic="XNYS")
        doc = dict(members=[m], mic="XNYS", as_of=str(day), schema_version=1,
                   source_system="MarketDataHub", source_relation="public.instruments+public.instrument_identifiers",
                   universe_kind="MKD_ACTIVE_LISTINGS", source_sha256=sha256(_canonical(base)).hexdigest(),
                   session_close=s.closes_at.isoformat(), available_after=s.cutoff.isoformat(),
                   captured_at=s.cutoff.isoformat())
        with TemporaryDirectory() as root:
            file = Path(root)/"snapshot"
            file.write_bytes(_canonical(doc))
            rows,h,_ = snapshot(file, "XNYS", s, s.cutoff)
            self.assertEqual(len(rows), 1)
            with self.assertRaises(ValueError):
                snapshot(file, "XNYS", s, s.cutoff - timedelta(seconds=1))
            doc["members"][0]["symbol"] = "OTHER"
            file.write_bytes(_canonical(doc))
            for expected in (h, None):
                with self.assertRaises(ValueError):
                    snapshot(file, "XNYS", s, s.cutoff, expected)
        candidate = dict(symbol="US", mic="XNYS", currency="USD", cik="1", mkd_candidate=None)
        r = partition(rows, rows, dict(markets={"SP500":[candidate]}), "us")
        self.assertEqual(r["counts"], {"unlinked":1})


class Sources(TestCase):
    def test_published_after_receipt(self):
        from quantedge.v2.registry import coverage
        args = ("id", "2026-12-01", "2026-12-16", "2026-12-17T14:00:00Z")
        c = dict(instrument="id", start=args[1], end=args[2], verified=True, identity_verified=True,
                 basis_verified=True, manifest_sha256=coverage([], *args)["manifest_sha256"],
                 zone="Europe/Paris", source="fixture", observed_at="2026-12-17T11:00:00Z",
                 available_at=args[-1], published_at="2026-12-17T12:00:00Z")
        self.assertIn("COVERAGE_PUBLICATION_LATE", coverage([], *args, certificate=c)["reasons"])
        c.update(published_at=c["observed_at"])
        self.assertTrue(coverage([], *args, certificate=c)["complete"])
        self.assertFalse(coverage([], *args, certificate=dict(c, source=" "))["complete"])

    def test_never_fill_a_gap_from_a_mirror(self):
        from quantedge.v2.admission import composite
        identity = dict(id="test", mic="XPAR", currency="EUR", basis="raw")
        days = ["2026-12-"+str(i) for i in range(14, 19)]
        at = "2026-12-18T21:00:00Z"
        secondary = [dict(identity, day=d, seen=at, high=2, low=1, open=1, close=2, volume=10,
                          digest="b"*64, provider="second") for d in days]
        primary = [dict(r, provider="first", digest="a"*64) for r in secondary if r["day"] != days[2]]
        self.assertEqual(composite(primary, secondary, days, identity, at)[2], secondary[2])
        for change in (dict(provider=" First "), dict(digest="a"*64), dict(basis="split_normalized"),
                       dict(volume=11), dict(digest="short")):
            with self.assertRaises(ValueError):
                composite(primary, [dict(r, **change) for r in secondary], days, identity, at)

    def test_immutable_receipt(self):
        from scripts.forward_evidence import store
        with TemporaryDirectory() as root:
            out = Path(root)
            a = store(out, dict(scope="research"))
            self.assertEqual(a, store(out, dict(scope="research")))
            (out/a).write_text("{}")
            with self.assertRaises(ValueError):
                store(out, dict(scope="research"))


class ArchiveRejects(TestCase):
    def test_partial_or_authorized_receipt(self):
        day = date(2026, 12, 17)
        now = exchange_sessions("XNYS", day, day)[0].cutoff
        receipt = dict(group="us", status="success", approval_performed=False, markets=[],
                       paper_calls=0, ledger_writes=0, real_orders=0, mkd_report=dict(success=True))
        for flag in (True, False):
            with self.assertRaisesRegex(ValueError, "unsafe receipt" if flag else "partial receipt"):
                audit(Path("."), day-timedelta(days=6), day, now, "us",
                      receipt=dict(receipt, execution_authorized=flag))
