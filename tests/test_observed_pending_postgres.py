import os
import threading
import unittest
import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import psycopg

from quantedge.paper_ledger import (initialize, record_pending_order,
                                    require_observed_paper_schema)
from quantedge.paper_ledger import confirm_pending_order
from quantedge.calendar import exchange_sessions
from quantedge.pending_paper_cycle import run_eod_paper_cycle


@unittest.skipUnless(os.environ.get("QE_TEST_PAPER_DSN"), "disposable PostgreSQL required")
class PendingOrderPostgresTests(unittest.TestCase):
    def setUp(self):
        self.order = {
            "order_id": uuid4(), "cycle_fingerprint": uuid4().hex * 2,
            "instrument_id": uuid4(), "side": "BUY", "quantity": 2,
            "signal_session": date(2026, 12, 7),
            "submitted_at": datetime(2026, 12, 7, 18, 0, tzinfo=timezone.utc),
            "execution_session": date(2026, 12, 8), "calendar": "XPAR",
            "provider": "yahoo", "currency": "EUR", "signal_price_eur": "100.00",
            "signal_quality": "staged_unverified",
            "signal_provenance": {"quality_status": "staged_unverified",
                                  "source": "MarketDataHub", "revision": 4},
            "simulation_warning": "SIMULATION ONLY — staged_unverified",
        }
        self.cycles = []
        with psycopg.connect(os.environ["QE_TEST_PAPER_DSN"]) as connection:
            initialize(connection)
            connection.execute("TRUNCATE qe_paper_trade,qe_paper_pending_order,qe_paper_observed_cycle,qe_paper_mark")
            connection.execute("UPDATE qe_paper_account SET cash=500 WHERE id=1")

    def insert(self):
        with psycopg.connect(os.environ["QE_TEST_PAPER_DSN"]) as connection:
            return record_pending_order(connection, **self.order)

    def tearDown(self):
        if not os.environ.get("QE_TEST_PAPER_DSN"):
            return
        with psycopg.connect(os.environ["QE_TEST_PAPER_DSN"]) as connection:
            connection.execute("DELETE FROM qe_paper_pending_order WHERE order_id=%s",
                               (self.order["order_id"],))
            for fingerprint in self.cycles:
                connection.execute("DELETE FROM qe_paper_observed_cycle WHERE cycle_fingerprint=%s",
                                   (fingerprint,))

    def test_cycle_refuses_pre_migration_schema_then_accepts_explicit_setup(self):
        with psycopg.connect(os.environ["QE_TEST_PAPER_DSN"]) as connection:
            connection.execute("DROP TABLE qe_paper_pending_order,qe_paper_observed_cycle")
            with self.assertRaisesRegex(ValueError, "schema migration required"):
                require_observed_paper_schema(connection)
            initialize(connection)
            require_observed_paper_schema(connection)

    def report_fixture(self):
        instrument = str(self.order["instrument_id"])
        signal_day = date(2026, 12, 8)
        close = exchange_sessions("XPAR", signal_day, signal_day)[0].closes_at
        signal_at = datetime(2026, 12, 8, 18, 0, tzinfo=timezone.utc)
        history_start = signal_day - timedelta(days=550)
        sessions = exchange_sessions("XPAR", history_start, signal_day)
        revisions = []
        for index, session in enumerate(sessions):
            price = 10 + index
            published = session.closes_at + timedelta(minutes=30)
            revisions.append({"session_date": session.day.isoformat(),
                "revision": 1, "quality_status": "valid",
                "published_at": published.isoformat(),
                "first_available_at": (published + timedelta(minutes=1)).isoformat(),
                "ingested_at": (published + timedelta(minutes=2)).isoformat(),
                "open": str(price-1), "high": str(price+1),
                "low": str(price-2), "close": str(price), "volume": 1000})
        benchmark_id = str(uuid4())
        benchmark_identity = {"instrument_id": benchmark_id, "symbol": "BMK",
            "mic": "XPAR", "currency": "EUR", "provider": "yahoo",
            "instrument_status": "active", "valid_from": "2020-01-01",
            "valid_to": None, "valid_at": signal_at.isoformat(),
            "benchmark_policy": {"source": "operator_approved_quantedge_paper_benchmarks",
                "approved_by": "test-approver",
                "approved_at": (signal_at-timedelta(days=1)).isoformat(),
                "sha256": "a"*64, "market_mic": "XPAR"}}
        benchmark_provenance = {"source": "MarketDataHub", "provider": "yahoo",
            "instrument_id": benchmark_id, "currency": "EUR",
            "current_identity": benchmark_identity, "quality_status": "valid",
            "session_start": history_start.isoformat(),
            "session_end": signal_day.isoformat(), "bar_count": len(revisions),
            "revisions": revisions, "live_execution_authorized": False}
        benchmark_provenance["sha256"] = hashlib.sha256(json.dumps(
            benchmark_provenance, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False).encode()).hexdigest()
        benchmark = {"source": "MarketDataHub", "instrument_id": benchmark_id,
            "symbol": "BMK", "provider": "yahoo", "currency": "EUR",
            "mic": "XPAR", "quality_status": "valid",
            "current_identity": benchmark_identity,
            "provenance": benchmark_provenance,
            "live_execution_authorized": False}
        benchmark["sha256"] = hashlib.sha256(json.dumps(
            benchmark, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False).encode()).hexdigest()
        provenance = {"source": "MarketDataHub", "provider": "yahoo",
            "instrument_id": instrument, "currency": "EUR", "quality_status": "valid",
            "current_identity": {"instrument_id": instrument, "symbol": "TEST",
                "mic": "XPAR", "currency": "EUR", "provider": "yahoo",
                "instrument_status": "active", "valid_from": "2020-01-01",
                "valid_to": None, "valid_at": signal_at.isoformat()},
            "session_start": history_start.isoformat(), "session_end": signal_day.isoformat(),
            "bar_count": len(revisions), "revisions": revisions,
            "benchmark": benchmark,
            "live_execution_authorized": False,
            "corporate_action_check": {
                "status": "no_visible_actions", "checked_from": history_start.isoformat(),
                "checked_through": "2026-12-09", "as_of": signal_at.isoformat()}}
        provenance["sha256"] = hashlib.sha256(json.dumps(
            provenance, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            allow_nan=False).encode()).hexdigest()
        row = {"instrument_id": instrument, "provider": "yahoo", "currency": "EUR",
            "momentum": 0, "close": 10.0, "trend_50_200": 0,
            "close_above_sma200": False, "annualized_volatility_63d": 0.1,
            "max_drawdown_252d": -0.1, "signal_session": signal_day.isoformat(),
            "signal_at": signal_at.isoformat(), "signal_close": close.isoformat(),
            "history_calendar": "XPAR", "research_candidate": False,
            "quality_status": "valid", "signal_provenance": provenance,
            "paper_data_checks": {"calendar_complete": True,
                "currency_mapping_valid": True, "non_future": True,
                "non_stale": True, "conflict_free": True,
                "provenance_complete": True, "current_identity_active": True,
                "corporate_action_free": True, "benchmark_complete": True},
            "paper_simulation_only": False, "certified": False,
            "paper_eligible": False, "simulation_warning": ""}
        report = {"ranked": [row], "rejected": [], "unique_candidates": 1,
            "source": "MKD_PAPER_SIMULATION_HISTORY", "paper_simulation_only": True,
            "certified": False, "paper_eligible": False}
        return report, {instrument}, signal_at

    @staticmethod
    def move_report_to_december_ninth(report):
        row = report["ranked"][0]
        new_day = date(2026, 12, 9)
        new_as_of = datetime(2026, 12, 9, 18, 0, tzinfo=timezone.utc)
        history_start = new_day - timedelta(days=550)
        sessions = exchange_sessions("XPAR", history_start, new_day)
        revisions = []
        for index, session in enumerate(sessions):
            price = 10 + index
            published = session.closes_at + timedelta(minutes=30)
            revisions.append({"session_date": session.day.isoformat(),
                "revision": 1, "quality_status": "valid",
                "published_at": published.isoformat(),
                "first_available_at": (published + timedelta(minutes=1)).isoformat(),
                "ingested_at": (published + timedelta(minutes=2)).isoformat(),
                "open": str(price-1), "high": str(price+1),
                "low": str(price-2), "close": str(price), "volume": 1000})
        row["signal_session"] = "2026-12-09"
        row["signal_at"] = new_as_of.isoformat()
        row["signal_close"] = exchange_sessions("XPAR", new_day, new_day)[0].closes_at.isoformat()
        provenance = row["signal_provenance"]
        provenance["session_start"] = history_start.isoformat()
        provenance["session_end"] = new_day.isoformat()
        provenance["bar_count"] = len(revisions)
        provenance["revisions"] = revisions
        provenance["current_identity"]["valid_at"] = new_as_of.isoformat()
        benchmark = provenance["benchmark"]
        benchmark["current_identity"]["valid_at"] = new_as_of.isoformat()
        benchmark["provenance"]["current_identity"]["valid_at"] = new_as_of.isoformat()
        benchmark["provenance"]["session_start"] = history_start.isoformat()
        benchmark["provenance"]["session_end"] = new_day.isoformat()
        benchmark["provenance"]["bar_count"] = len(revisions)
        benchmark["provenance"]["revisions"] = revisions
        benchmark["provenance"].pop("sha256", None)
        benchmark["provenance"]["sha256"] = hashlib.sha256(json.dumps(
            benchmark["provenance"], sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False).encode()).hexdigest()
        benchmark.pop("sha256", None)
        benchmark["sha256"] = hashlib.sha256(json.dumps(
            benchmark, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False).encode()).hexdigest()
        provenance["corporate_action_check"].update(
            checked_from=history_start.isoformat(), checked_through="2026-12-10",
            as_of=new_as_of.isoformat())
        provenance["sha256"] = hashlib.sha256(json.dumps(
            {key: value for key, value in provenance.items() if key != "sha256"},
            sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            allow_nan=False).encode()).hexdigest()
        return new_as_of

    def run_report(self, report, expected, as_of):
        with psycopg.connect(os.environ["QE_TEST_PAPER_DSN"]) as connection:
            return run_eod_paper_cycle(None, connection, report, expected, as_of=as_of,
                allow_staged_simulation=False, authorized=True)

    def test_expired_unobserved_pending_order_is_cancelled_and_cash_marked(self):
        class EmptyCursor:
            description = None
            query = ""
            def __enter__(self): return self
            def __exit__(self, *_args): return False
            def execute(self, query, *_params):
                self.query = " ".join(query.split())
                self.description = [type("Column", (), {"name": "x"})()]
            def fetchone(self):
                if "to_regclass" in self.query: return ("public.corporate_actions",)
                if "information_schema.columns" in self.query: return (4,)
                return None
            def fetchall(self): return []
            def fetchmany(self, _count): return []

        class EmptyMarketData:
            def cursor(self): return EmptyCursor()

        report, expected, as_of = self.report_fixture()
        self.assertEqual(self.insert(), "recorded")
        # The queued XPAR open was Dec 8; by the Dec 9 cutoff it must not be
        # resurrected without complete observed data.
        as_of = self.move_report_to_december_ninth(report)
        with psycopg.connect(os.environ["QE_TEST_PAPER_DSN"]) as connection:
            before_cash = connection.execute(
                "SELECT cash FROM qe_paper_account WHERE id=1").fetchone()[0]
            result = run_eod_paper_cycle(EmptyMarketData(), connection, report,
                expected, as_of=as_of, allow_staged_simulation=False, authorized=True)
            order = connection.execute(
                "SELECT status,cancel_reason FROM qe_paper_pending_order WHERE order_id=%s",
                (self.order["order_id"],)).fetchone()
            trades = connection.execute(
                "SELECT count(*) FROM qe_paper_trade WHERE event_id=%s",
                (self.order["order_id"],)).fetchone()[0]
            after_cash = connection.execute(
                "SELECT cash FROM qe_paper_account WHERE id=1").fetchone()[0]
            mark = connection.execute(
                "SELECT cash,equity,positions,quality_status FROM qe_paper_mark WHERE mark_date=%s",
                (as_of.date(),)).fetchone()
        self.cycles.append(result["cycle_fingerprint"])
        self.assertEqual(order[0], "cancelled")
        self.assertEqual(order[1], "execution_session_closed_without_complete_observation")
        self.assertEqual(trades, 0)
        self.assertEqual(before_cash, after_cash)
        self.assertEqual(result["mark"]["status"], "recorded")
        self.assertEqual(mark[0], before_cash)
        self.assertEqual(mark[1], before_cash)
        self.assertEqual(mark[2], [])
        self.assertEqual(mark[3], "valid")

    def test_eod_confirmed_fill_is_marked_from_same_completed_session(self):
        from decimal import Decimal
        execution_session = date(2026, 12, 8)
        session = exchange_sessions("XPAR", execution_session, execution_session)[0]
        first_available_at = session.closes_at.replace(minute=40)
        ingested_at = session.closes_at.replace(minute=42)
        bar = (Decimal("10"), Decimal("11"), Decimal("9"), Decimal("11"), 1000,
               "EUR", "valid",
               first_available_at, first_available_at, ingested_at, 1)
        mark_session = exchange_sessions("XPAR", date(2026, 12, 9),
                                          date(2026, 12, 9))[0]
        mark_published = mark_session.closes_at.replace(minute=40)
        mark_ingested = mark_session.closes_at.replace(minute=42)

        class MarketCursor:
            def __init__(self): self.query = ""
            def __enter__(self): return self
            def __exit__(self, *_args): return False
            def execute(self, query, _params): self.query = " ".join(query.split())
            def fetchone(self):
                if "to_regclass" in self.query: return ("public.corporate_actions",)
                if "information_schema.columns" in self.query: return (4,)
                return None
            def fetchall(self): return []
            def fetchmany(self, _count):
                if "SELECT open, high, low, close, volume" in self.query:
                    return [bar]
                return [(mark_session.day, Decimal("12"), "EUR", "valid",
                         mark_published, mark_published, mark_ingested, 1)]

        class MarketData:
            def cursor(self): return MarketCursor()

        report, expected, _ = self.report_fixture()
        as_of = self.move_report_to_december_ninth(report)
        self.assertEqual(self.insert(), "recorded")
        with psycopg.connect(os.environ["QE_TEST_PAPER_DSN"]) as connection:
            result = run_eod_paper_cycle(MarketData(), connection, report, expected,
                as_of=as_of, allow_staged_simulation=False, authorized=True)
            order = connection.execute(
                "SELECT status,execution_at,first_available_at,ingested_at,recorded_at "
                "FROM qe_paper_pending_order WHERE order_id=%s",
                (self.order["order_id"],)).fetchone()
            trade = connection.execute(
                "SELECT count(*),sum(quantity) FROM qe_paper_trade WHERE event_id=%s",
                (self.order["order_id"],)).fetchone()
            mark = connection.execute(
                "SELECT mark_date,cash,equity,positions,quality_status,provenance "
                "FROM qe_paper_mark WHERE mark_date=%s", (mark_session.day,)).fetchone()
        self.cycles.append(result["cycle_fingerprint"])
        self.assertEqual(order[0], "filled")
        self.assertEqual(result["quality_status"], "staged_unverified")
        self.assertIn("staged_unverified", result["data_warning"])
        self.assertEqual(order[1], session.opens_at)
        self.assertEqual(order[2], first_available_at)
        self.assertEqual(order[3], ingested_at)
        self.assertEqual(order[4], as_of)
        self.assertEqual(trade, (1, 2))
        self.assertEqual(mark[0], mark_session.day)
        self.assertEqual(mark[1], Decimal("480.00000000"))
        self.assertEqual(mark[2], Decimal("504.00000000"))
        self.assertEqual(mark[3][0]["quantity"], 2)
        self.assertEqual(mark[4], "staged_unverified")
        mark_provenance = mark[5][str(self.order["instrument_id"])]
        self.assertEqual(mark_provenance["session_date"], mark_session.day.isoformat())
        self.assertEqual(mark_provenance["ingested_at"], mark_ingested.isoformat())
        self.assertEqual(mark_provenance["position_quality_status"], "staged_unverified")
        self.assertIn("staged_unverified", mark_provenance["position_simulation_warning"])

    def test_gap_cancels_without_resizing(self):
        from unittest.mock import patch
        from decimal import Decimal
        report, expected, _ = self.report_fixture()
        cutoff = self.move_report_to_december_ninth(report)
        self.assertEqual(self.insert(), "recorded")
        observation=dict(open_eur=Decimal("51"),execution_at=self.order["submitted_at"]+timedelta(hours=14))
        with patch("quantedge.pending_paper_cycle.load_open_confirmation",return_value=observation):
            first = self.run_report(report,expected,cutoff)
            self.assertFalse(first["filled"])
            self.assertEqual(self.run_report(report,expected,cutoff)["status"],"duplicate")
        with psycopg.connect(os.environ["QE_TEST_PAPER_DSN"]) as db:
            self.assertEqual(db.execute("SELECT status,cancel_reason FROM qe_paper_pending_order").fetchall(),
                             [("cancelled","opening_risk:EXPOSURE")])
            self.assertEqual(db.execute("SELECT cash FROM qe_paper_account").fetchone()[0],500)
            self.assertEqual(db.execute("SELECT count(*) FROM qe_paper_trade").fetchone()[0],0)

    def test_unsettled_order_does_not_abort_valuation(self):
        from unittest.mock import patch
        report, expected, cutoff = self.report_fixture()
        self.order.update(signal_session=date(2026,12,8),submitted_at=cutoff,execution_session=date(2026,12,9))
        self.assertEqual(self.insert(), "recorded")
        with patch("quantedge.pending_paper_cycle.load_open_confirmation",return_value=None):
            first=self.run_report(report,expected,cutoff)
        self.assertEqual(first["new_orders_pending"],0)
        self.assertEqual(first["pending_total"],1)
        self.assertEqual(first["mark"]["status"],"recorded")

    def test_repair_after_commit_without_replay(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from quantedge.v2.receipt import claim
        from scripts.reconcile_paper import reconcile
        from unittest.mock import patch
        report, expected, cutoff = self.report_fixture()
        day = cutoff.date()
        state = dict(status="running", execution_day=str(day), started_at=cutoff.isoformat(),
                     execution_authorized=False, manifest_sha256="b"*64, mkd_report_sha256="a"*64)
        schedule = claim(state)
        state.update(schedule)
        migration = (Path(__file__).parents[1]/"scripts/migrations/observed_receipt.sql").read_text()
        dsn = os.environ["QE_TEST_PAPER_DSN"]
        with psycopg.connect(dsn, autocommit=True) as db:
            db.execute(migration)
            db.execute(migration)
            def run():
                return run_eod_paper_cycle(None, db, report, expected, as_of=cutoff,
                                           schedule=schedule, authorized=True)
            with patch("quantedge.v2.receipt.store", side_effect=ValueError("crash")):
                self.assertRaisesRegex(ValueError, "crash", run)
            for table in ("qe_paper_observed_cycle","qe_paper_pending_order","qe_paper_mark"):
                self.assertEqual(db.execute("SELECT count(*) FROM "+table).fetchone(), (0,))
            result = run()
            self.assertEqual(run()["status"],"duplicate")
            with patch.dict(schedule,claim_sha256="0"*64):
                self.assertRaisesRegex(ValueError, "inconsistent scheduler receipt", run)
            db.read_only=True
            with TemporaryDirectory() as tmp:
                folder = Path(tmp)
                (folder/"scheduler.lock").touch()
                path = folder / (str(day)+".json")
                path.write_text(json.dumps(dict(state, manifest_sha256="e"*64)))
                self.assertRaises(ValueError, reconcile, db, folder, day)
                path.write_text(json.dumps(state))
                self.assertEqual(reconcile(db,folder,day),"recovered")
                restored = json.loads(path.read_text())
                self.assertEqual(restored["mark"],result["mark"])
                self.assertEqual(restored["cycle_fingerprint"],result["cycle_fingerprint"])
                self.assertEqual(reconcile(db,folder,day),"already_recorded")
                self.assertEqual(db.execute("SELECT count(*) FROM qe_paper_observed_cycle").fetchone(),(1,))

    def test_eod_cycle_is_idempotent_in_postgresql(self):
        report, expected, as_of = self.report_fixture()
        first = self.run_report(report, expected, as_of)
        second = self.run_report(report, expected, as_of)
        self.assertEqual(first["status"], "recorded")
        self.assertEqual(first["new_orders_pending"], 0)
        self.assertEqual(second["status"], "duplicate")
        self.assertEqual(second["filled"], [])
        self.cycles.append(first["cycle_fingerprint"])

    def test_concurrent_eod_cycle_records_one_cycle(self):
        report, expected, as_of = self.report_fixture()
        barrier = threading.Barrier(2)
        results, errors = [], []

        def worker():
            try:
                barrier.wait(timeout=10)
                results.append(self.run_report(report, expected, as_of))
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
        self.assertCountEqual([item["status"] for item in results],
                              ["recorded", "duplicate"])
        self.cycles.append(results[0]["cycle_fingerprint"])

    def test_pending_order_insert_is_idempotent(self):
        self.assertEqual(self.insert(), "recorded")
        self.assertEqual(self.insert(), "duplicate")
        with psycopg.connect(os.environ["QE_TEST_PAPER_DSN"]) as connection:
            count = connection.execute(
                "SELECT count(*) FROM qe_paper_pending_order WHERE order_id=%s",
                (self.order["order_id"],)).fetchone()[0]
        self.assertEqual(count, 1)

    def test_concurrent_insert_has_one_persisted_pending_order(self):
        barrier = threading.Barrier(2)
        results, errors = [], []

        def worker():
            try:
                barrier.wait(timeout=10)
                results.append(self.insert())
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
        self.assertCountEqual(results, ["recorded", "duplicate"])
        with psycopg.connect(os.environ["QE_TEST_PAPER_DSN"]) as connection:
            count = connection.execute(
                "SELECT count(*) FROM qe_paper_pending_order WHERE order_id=%s",
                (self.order["order_id"],)).fetchone()[0]
        self.assertEqual(count, 1)

    def test_fill_uses_open_time_and_keeps_later_observation_and_recording(self):
        from decimal import Decimal
        execution_session = date(2026, 12, 8)
        market_session = exchange_sessions("XPAR", execution_session,
                                           execution_session)[0]
        submitted_at = datetime(2026, 12, 7, 18, 0, tzinfo=timezone.utc)
        first_available_at = market_session.closes_at.replace(minute=40)
        recorded_at = market_session.closes_at.replace(minute=45)
        ingested_at = market_session.closes_at.replace(minute=42)
        order = dict(self.order, signal_quality="valid", signal_provenance={
            "source": "MarketDataHub", "quality_status": "valid",
            "instrument_id": str(self.order["instrument_id"]), "currency": "EUR",
        }, simulation_warning="", submitted_at=submitted_at,
            execution_session=execution_session)
        provenance = {
            "source": "MarketDataHub", "provider": "yahoo",
            "instrument_id": str(order["instrument_id"]), "currency": "EUR",
            "quality_status": "valid", "session_date": execution_session.isoformat(),
            "revision": 1, "published_at": first_available_at.isoformat(),
            "first_available_at": first_available_at.isoformat(),
            "ingested_at": ingested_at.isoformat(),
            "submitted_at": submitted_at.isoformat(),
            "execution_at": market_session.opens_at.isoformat(),
            "recorded_at": recorded_at.isoformat(),
            "execution_mode": "pending_open_confirmed_by_eod",
            "confirmed_after_execution": True,
        }
        observation = {"execution_at": market_session.opens_at,
            "first_available_at": first_available_at, "ingested_at": ingested_at,
            "confirmation_recorded_at": recorded_at, "recorded_at": recorded_at,
            "open_eur": Decimal("10"), "close_eur": Decimal("11"),
            "quality_status": "valid", "provenance": provenance,
            "simulation_warning": ""}
        with psycopg.connect(os.environ["QE_TEST_PAPER_DSN"]) as connection:
            initialize(connection)
            old_cash = connection.execute(
                "SELECT cash FROM qe_paper_account WHERE id=1").fetchone()[0]
            try:
                order_id = order["order_id"]
                self.order = order
                self.assertEqual(record_pending_order(connection, **order), "recorded")
                self.assertEqual(confirm_pending_order(connection, order_id, observation),
                                 "recorded")
                self.assertEqual(confirm_pending_order(connection, order_id, observation),
                                 "duplicate")
                times = connection.execute(
                    "SELECT executed_at,first_available_at,ingested_at,recorded_at "
                    "FROM qe_paper_trade WHERE event_id=%s", (order_id,)).fetchone()
                self.assertEqual(times[0], market_session.opens_at)
                self.assertEqual(times[1], first_available_at)
                self.assertEqual(times[2], ingested_at)
                self.assertEqual(times[3], recorded_at)
                self.assertLess(times[0], times[1])
                self.assertLessEqual(times[1], times[2])
                self.assertLessEqual(times[2], times[3])
            finally:
                connection.execute("DELETE FROM qe_paper_trade WHERE event_id=%s",
                                   (order["order_id"],))
                connection.execute("DELETE FROM qe_paper_pending_order WHERE order_id=%s",
                                   (order["order_id"],))
                connection.execute("UPDATE qe_paper_account SET cash=%s WHERE id=1",
                                   (old_cash,))


if __name__ == "__main__":
    unittest.main()
