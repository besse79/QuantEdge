"""Isolated test cluster only. No configured/application connection strings."""

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256

import psycopg

from quantedge.v2 import registry as r

DOC = b"isolated evidence fixture"
AT = "2026-12-10T14:00:00Z"
PAY = "2026-12-11T17:00:00Z"


def event(kind="ordinary_dividend", **changes):
    e = dict(
        event_id="A/1",
        instrument="A",
        kind=kind,
        source="https://test.invalid/evidence",
        digest=sha256(DOC).hexdigest(),
        status="VERIFIED",
        revision=1,
        identity_checked=True,
        basis_checked=True,
        terms_checked=True,
        basis="raw",
        currency="USD",
        observed_at="2026-12-09T14:00:00Z",
        published_at="2026-12-09T11:00:00Z",
        available_at="2026-12-09T16:00:00Z",
        effective=AT[:10],
        zone="America/New_York",
    )
    if kind in r.CASH:
        e.update(
            amount="0.25", ex=AT[:10], record=AT[:10], payment=PAY[:10], credited_at=PAY
        )
    if kind in r.IDENTITY | r.EXCHANGE | {"spinoff"}:
        e.update(
            target="B",
            target_checked=True,
            target_currency="USD",
            numerator=1,
            denominator=1,
        )
    return dict(e, **changes)


from uuid import uuid4

from psycopg import sql

DSN = os.environ.get("QE_TEST_PAPER_DSN")
DB = "qe_v2_test_" + uuid4().hex


def connect():
    return psycopg.connect(DSN, dbname=DB, autocommit=True)


@unittest.skipUnless(DSN, "disposable PostgreSQL required")
class EventTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with psycopg.connect(DSN, autocommit=True) as db:
            if db.info.dbname != "quantedge_paper":
                raise ValueError("unexpected test database")
            db.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(DB)))

    @classmethod
    def tearDownClass(cls):
        with psycopg.connect(DSN, autocommit=True) as db:
            db.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(DB)))

    def setUp(self):
        self.db = connect()
        self.addCleanup(self.db.close)
        self.db.execute("DROP SCHEMA IF EXISTS qe_events CASCADE")
        r.init(self.db)
        r.open_book(self.db, {"A": "1.5"})

    def book(self, e):
        r.register(self.db, e, evidence=DOC)
        return r.advance(self.db, AT)

    def test_dividend(self):
        a = self.book(event())
        self.assertEqual(a["cash"], {})
        self.assertEqual(a["rights"]["A/1"]["value"], "0.375")
        self.assertEqual(r.advance(self.db, PAY)["cash"], {"USD": "0.375"})

    def test_special(self):
        self.book(event("special_dividend", amount="0.33333333"))
        self.assertEqual(r.advance(self.db, PAY)["cash"], {"USD": "0.499999995"})

    def test_capital_return(self):
        self.book(event("capital_return", currency="EUR", zone="Europe/Paris"))
        self.assertEqual(r.advance(self.db, PAY)["cash"], {"EUR": "0.375"})

    def test_forward_split(self):
        e = event("split", numerator=3, denominator=1)
        self.assertEqual(self.book(e)["shares"], {"A": "4.5"})
        self.assertEqual(
            r.adjusted_reference("100", "2026-12-09", "A", [e], AT) * 3, 100
        )
        self.assertEqual(
            r.adjusted_reference(
                "100", "2026-12-09", "A", [dict(e, basis="split_normalized")], AT
            ),
            100,
        )

    def test_reverse(self):
        self.assertEqual(
            self.book(event("reverse_split", numerator=1, denominator=4))["shares"],
            {"A": "0.375"},
        )

    def test_stock_distribution(self):
        a = self.book(
            event(
                "stock_dividend",
                numerator=11,
                denominator=10,
                ex=AT[:10],
                payment=AT[:10],
            )
        )
        self.assertEqual(a["shares"], {"A": "1.65"})

    def test_spinoff(self):
        e = event("spinoff", denominator=5)
        self.assertEqual(self.book(e)["shares"], {"A": "1.5", "B": "0.3"})
        self.assertRaises(
            ValueError, r.adjusted_reference, "10", "2026-12-09", "A", [e], AT
        )

    def test_merger(self):
        self.assertEqual(
            self.book(
                event(
                    "merger", numerator=2, amount="8", payment=PAY[:10], credited_at=PAY
                )
            )["shares"],
            {"B": "3"},
        )
        self.assertEqual(r.advance(self.db, PAY)["cash"], {"USD": "12"})

    def test_acquisition(self):
        a = self.book(
            event(
                "acquisition",
                numerator=0,
                target=None,
                amount="1",
                payment=AT[:10],
                credited_at=AT,
            )
        )
        self.assertEqual(a["cash"], {"USD": "1.5"})
        self.assertFalse(a["shares"])

    def test_delisting(self):
        self.assertRaises(ValueError, r.validate, event("delisting"))
        a = self.book(event("delisting", worthless_confirmed=True))
        self.assertEqual((a["shares"], a["retired"]), ({}, ["A"]))

    def test_identity_chain(self):
        for i, k in enumerate(["ticker", "isin", "venue"]):
            dt = AT.replace("10T", str(10 + i) + "T")
            e = event(
                k,
                instrument="ABCD"[i],
                target="ABCD"[i + 1],
                event_id=str(i),
                effective=dt[:10],
            )
            r.register(self.db, e, evidence=DOC)
            self.assertEqual(r.advance(self.db, dt)["shares"], {"ABCD"[i + 1]: "1.5"})

    def test_late_revision(self):
        self.book(event())
        v = event(revision=2, amount="0.30", available_at=PAY)
        r.register(self.db, v, evidence=DOC)
        self.assertEqual(r.visible(self.db, AT), [event()])
        self.assertEqual(r.visible(self.db, PAY), [v])
        with self.assertRaisesRegex(ValueError, "reconciled"):
            r.advance(self.db, PAY)
        self.assertFalse(r.read(self.db)["cash"])

    def test_revised_before_open(self):
        r.register(self.db, event(), evidence=DOC)
        self.book(event(revision=2, amount="0.37", available_at="2026-12-10T12:00:00Z"))
        self.assertEqual(r.advance(self.db, PAY)["cash"], {"USD": "0.555"})

    def test_total_return(self):
        self.assertRaises(ValueError, self.book, event(basis="total_return"))
        self.assertRaises(ValueError, self.book, event(basis="split_normalized"))

    def test_precision(self):
        with self.assertRaisesRegex(ValueError, "cash in lieu"):
            self.book(event("reverse_split", numerator=1, denominator=7))
        self.assertEqual(r.read(self.db)["shares"], {"A": "1.5"})

    def test_same_day_conflict(self):
        for ref in ("a", "b"):
            r.register(self.db, event(event_id=ref), evidence=DOC)
        self.assertRaises(ValueError, r.advance, self.db, AT)
        self.assertFalse(r.read(self.db)["rights"])
        self.assertEqual(
            self.db.execute("select count(*) from qe_events.postings").fetchone()[0], 0
        )

    def test_pit(self):
        r.register(self.db, event(published_at=None), evidence=DOC)
        with self.assertRaisesRegex(ValueError, "PIT"):
            r.advance(self.db, AT, historical=True)
        self.assertTrue(r.advance(self.db, AT)["rights"])

    def test_dedup(self):
        self.book(event())
        self.assertFalse(r.register(self.db, event(), evidence=DOC))
        self.assertRaises(
            ValueError, r.register, self.db, event(amount="1"), evidence=DOC
        )
        self.assertEqual(r.advance(self.db, PAY), r.advance(self.db, PAY))

    def test_untrusted(self):
        self.assertRaises(ValueError, r.register, self.db, event(), evidence=b"other")
        for change in (
            dict(terms_checked=False),
            dict(identity_checked=False),
            dict(basis_checked=False),
            dict(election_required=True),
            dict(amount="NaN"),
            dict(revision=0),
            dict(available_at="2025-01-01T10:00:00Z"),
            dict(published_at="2026-12-10"),
        ):
            with self.subTest(change=change):
                self.assertRaises(ValueError, r.validate, event(**change))

    def test_migration(self):
        self.book(event())
        r.init(self.db)
        self.assertEqual(r.visible(self.db, AT), [event()])
        for statement in (
            "DELETE FROM qe_events.revisions",
            "TRUNCATE qe_events.payments",
            "UPDATE qe_events.postings SET revision=3",
        ):
            self.assertRaises(psycopg.Error, self.db.execute, statement)

    def test_timing(self):
        r.register(self.db, event(), evidence=DOC)
        self.assertFalse(r.advance(self.db, "2026-12-10T02:00:00Z")["rights"])
        self.assertRaises(ValueError, r.advance, self.db, PAY)

    def test_z_concurrency(self):
        def task(index):
            with connect() as db:
                new = r.register(db, event(), evidence=DOC)
                r.advance(db, AT)
                return new

        def settle(index):
            with connect() as db:
                return r.advance(db, PAY)["cash"]

        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(sum(pool.map(task, range(12))), 1)
            self.assertEqual(list(pool.map(settle, range(12))), [{"USD": "0.375"}] * 12)
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM qe_events.payments").fetchone()[0], 1
        )

    def test_candidate_exposure(self):
        r.register(self.db, event(status="CANDIDATE"))
        with self.assertRaisesRegex(ValueError, "unqualified"):
            r.advance(self.db, AT)

    def test_coverage(self):
        def window(items, **opts):
            return r.coverage(items, "A", "2026-12-03", AT[:10], AT, **opts)

        a = window([])
        self.assertFalse(a["complete"])
        c = dict(
            instrument="A",
            start="2026-12-03",
            end=AT[:10],
            verified=True,
            source="test fixture",
            identity_verified=True,
            basis_verified=True,
            zone="America/New_York",
            observed_at=AT,
            available_at=AT,
            manifest_sha256=a["manifest_sha256"],
        )
        self.assertTrue(window([], certificate=c)["complete"])
        self.assertFalse(window([], certificate=c, historical=True)["complete"])
        self.assertFalse(window([event()], certificate=c)["complete"])
        self.assertFalse(window([], certificate=dict(c, available_at=PAY))["complete"])
        self.assertFalse(window([], certificate=c)["authorized"])

    def test_payment_date_only(self):
        self.book(event(credited_at=None))
        self.assertFalse(r.advance(self.db, PAY)["cash"])
        self.assertEqual(
            r.advance(self.db, "2026-12-12T10:00:00Z")["cash"], {"USD": "0.375"}
        )

    def test_mixed_coverage(self):
        e = event()
        c = r.coverage([e, e], "A", AT[:10], AT[:10], AT)
        self.assertIn("AMBIGUOUS_REVISION", c["reasons"])
        self.assertIn("SAME_SESSION_SEQUENCE_UNRESOLVED", c["reasons"])

    def test_adjustment_history(self):
        e = event("split", numerator=3, denominator=1)
        f = event(
            "reverse_split",
            numerator=1,
            denominator=2,
            event_id="A/2",
            effective=PAY[:10],
        )

        def price(events, at=PAY):
            return r.adjusted_reference(
                "120", "2026-12-09", "A", events, at, historical=True
            )

        self.assertEqual(price([e, e]), 40)
        self.assertEqual(price([e, f]), 80)
        self.assertEqual(price([e, f], AT), 40)
        self.assertEqual(price([dict(e, basis="split_normalized"), f]), 240)
        self.assertRaises(ValueError, price, [e, dict(e, numerator=4)])
        self.assertRaises(ValueError, price, [e, dict(e, event_id="A/2")])
        self.assertRaises(
            ValueError, price, [dict(e, available_at="2026-12-14T09:00:00Z")]
        )
        self.assertRaises(ValueError, price, [dict(e, published_at=None)])

    def test_replay_does_not_create_new_rights(self):
        self.book(event())
        self.db.execute(
            """UPDATE qe_events.book SET payload=jsonb_set(payload,'{shares}','{}') WHERE id=1"""
        )
        self.assertEqual(r.advance(self.db, PAY)["cash"], {"USD": "0.375"})
        self.assertRaises(ValueError, r.advance, self.db, AT)

    def test_atomic_revision(self):
        self.book(event("split", numerator=2))
        r.register(
            self.db,
            event(
                "split", numerator=2, status="WITHDRAWN", revision=2, available_at=PAY
            ),
        )
        self.assertRaises(ValueError, r.advance, self.db, PAY)
        self.assertEqual(r.read(self.db)["shares"], {"A": "3"})

    def test_conflicting_target(self):
        self.assertRaises(ValueError, self.book, event("isin", target="A"))
        self.assertRaises(ValueError, self.book, event("venue", target_currency="EUR"))
        self.assertRaises(ValueError, self.book, event("merger", target_checked=False))

    def test_receipt_is_atomic_and_immutable(self):
        from quantedge.v2.evidence import bind, latest

        e, row = example_review()
        r.register(self.db, e, evidence=DOC)

        def record(rows):
            body = r.encoded(rows).encode()
            return bind(self.db, body, sha256(body).hexdigest(), AT)

        self.assertRaises(ValueError, record, [row, row])
        self.assertRaises(ValueError, latest, self.db)
        self.assertRaises(ValueError, bind, self.db, b"[]", "0" * 64, AT)
        result = record([row])
        self.assertEqual(result, record([row]))
        self.assertEqual(result, latest(self.db))
        self.assertFalse(result["cash_credit_permitted"])
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM qe_events.payments").fetchone()[0], 0
        )
        self.assertRaises(
            psycopg.Error, self.db.execute, "TRUNCATE qe_events.diagnostics"
        )


def example_review():
    terms = [AT[:10], "0.250", AT[:10], PAY[:10]]
    e = event(status="CANDIDATE", resolution="EXACT", source_terms=terms, symbol="AAA")
    verdict = dict(
        evidence_at=AT,
        amount="0.25",
        resolution="EXACT",
        source_terms=terms,
        cash_credit_permitted=False,
        economic_value_qualified=False,
    )
    row = dict(
        event_id=e["event_id"],
        symbol="AAA",
        provider_day=e["effective"],
        digest=e["digest"],
        verdict=verdict,
        price=dict(
            previous_day="2026-12-09",
            close_before=100,
            adj_before=99.75,
            close_after=100,
            adj_after=100,
        ),
        in_scope=True,
        authorized=False,
    )
    return e, row


class BasisTests(unittest.TestCase):
    def test_forbidden(self):
        from quantedge.v2.evidence import inspect

        for changes in (
            dict(authorized=True),
            dict(digest="b" * 64),
            dict(symbol="BBB"),
        ):
            e, row = example_review()
            self.assertRaises(ValueError, inspect, e, dict(row, **changes), AT)
        for changes in (
            dict(evidence_at=PAY),
            dict(cash_credit_permitted=True),
            dict(amount="0.251"),
        ):
            e, row = example_review()
            row["verdict"].update(changes)
            self.assertRaises(ValueError, inspect, e, row, AT)
        e, row = example_review()
        row["price"]["adj_before"] = 100
        self.assertRaises(ValueError, inspect, e, row, AT)

    def test_rounding_and_identity(self):
        from quantedge.v2.evidence import inspect

        e, row = example_review()
        for source, label in [
            ("0.2501", "ROUNDED_FEED_ONLY"),
            ("0.25001", "INDISTINGUISHABLE"),
        ]:
            e["source_terms"][1] = source
            e["resolution"] = row["verdict"]["resolution"] = "THREE_DECIMAL_CANDIDATE"
            self.assertIn(label, inspect(e, row, AT)["flags"])
        e["resolution"] = row["verdict"]["resolution"] = "HISTORICAL_SYMBOL_CONFLICT"
        self.assertIn("FOREIGN_IDENTITY", inspect(e, row, AT)["flags"])
