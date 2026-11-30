import unittest
import sqlite3
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal
from unittest.mock import MagicMock
from quantedge.fx import eur_rate, convert_to_eur

class FxTests(unittest.TestCase):
    def test_latest_date_checks_both_directions_and_visible_revisions(self):
        # Execute the production selection against synthetic in-memory data;
        # emulate PostgreSQL's FETCH WITH TIES on the final date ordering.
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("""CREATE TABLE fx_eod
            (effective_date text, rate text, quality_status text, base text,
             quote text, published_at text, first_available_at text,
             provider text, revision integer)""")
        day = date(2026, 11, 26)
        cutoff = datetime(2026, 11, 26, 23, tzinfo=timezone.utc)
        def add(d, rate, base, quote, revision, available):
            db.execute("INSERT INTO fx_eod VALUES (?,?,?,?,?,?,?,?,?)",
                       (d, rate, "valid", base, quote, available, available,
                        "test", revision))
        add("2026-11-25", "0.7", "USD", "EUR", 1, "2026-11-25T18:00:00+00:00")
        add("2026-11-26", "1.1", "EUR", "USD", 1, "2026-11-26T18:00:00+00:00")
        add("2026-11-26", "1.25", "EUR", "USD", 2, "2026-11-26T19:00:00+00:00")
        add("2026-11-26", "1.3", "EUR", "USD", 3, "2026-11-27T01:00:00+00:00")

        class Cursor:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def execute(self, sql, params):
                sql = sql.replace("public.fx_eod", "fx_eod").replace("%s", "?")
                sql = sql.replace("FETCH FIRST 1 ROW WITH TIES", "")
                self.rows = db.execute(sql, tuple(v.isoformat() if hasattr(v, "isoformat") else v for v in params)).fetchall()
            def fetchmany(self, count):
                if not self.rows: return []
                latest = self.rows[0][0]
                return [(date.fromisoformat(r[0]), *r[1:5],
                         datetime.fromisoformat(r[5]), datetime.fromisoformat(r[6]))
                        for r in self.rows if r[0] == latest][:count]
        class Connection:
            def cursor(self): return Cursor()
        args = dict(day=day, as_of=cutoff, provider="test")
        self.assertEqual(eur_rate(Connection(), "USD", **args), Decimal("0.8"))
        add("2026-11-26", "0.79", "USD", "EUR", 1, "2026-11-26T20:00:00+00:00")
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            eur_rate(Connection(), "USD", **args)
        db.execute("DELETE FROM fx_eod WHERE base='USD' AND effective_date='2026-11-26'")
        add("2026-11-26", "1.24", "EUR", "USD", 2, "2026-11-26T20:00:00+00:00")
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            eur_rate(Connection(), "USD", **args)

    def test_ambiguous_latest_revision_is_rejected(self):
        c = MagicMock()
        cursor = c.cursor.return_value.__enter__.return_value
        day = date(2026, 11, 26)
        cutoff = datetime(2026, 11, 26, 23, tzinfo=timezone.utc)
        row = (day, Decimal("1.25"), "valid", "EUR", "USD", cutoff, cutoff)
        cursor.fetchmany.return_value = [row, row]
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            eur_rate(c, "USD", day=day, as_of=cutoff, provider="test")
        self.assertIn("WITH TIES", cursor.execute.call_args.args[0])

    def test_conversion_and_staleness(self):
        c=MagicMock()
        cursor=c.cursor.return_value.__enter__.return_value
        day=date(2026,11,26)
        args=dict(day=day,as_of=datetime(2026,11,26,23,tzinfo=timezone.utc),provider="test")
        observed=datetime(2026,11,26,20,tzinfo=timezone.utc)
        cursor.fetchmany.return_value=[(day,Decimal("1.25"),"valid","EUR","USD",observed,observed)]
        self.assertEqual(convert_to_eur(100,eur_rate(c,"USD",**args)),80)
        cursor.fetchmany.return_value=[(day,Decimal(".8"),"valid","USD","EUR",observed,observed)]
        self.assertEqual(eur_rate(c,"USD",**args),Decimal(".8"))
        for row in (None,(day-timedelta(days=5),1,"valid","EUR","USD",observed,observed),(day,1,"legacy_unverified","EUR","USD",observed,observed),
                    (day+timedelta(days=1),1,"valid","EUR","USD",observed,observed),
                    (day,1,"valid","EUR","GBP",observed,observed),
                    (day,1,"valid","EUR","USD",observed,args["as_of"]+timedelta(seconds=1)),
                    (day,1,"valid","EUR","USD",observed,observed-timedelta(seconds=1))):
            cursor.fetchmany.return_value=[] if row is None else [row]
            with self.assertRaises(ValueError):
                eur_rate(c,"USD",**args)

    def test_identity_rate_requires_aware_cutoff(self):
        c=MagicMock()
        day=date(2026,11,26)
        for currency in ("EUR","USD"):
            with self.assertRaises(ValueError):
                eur_rate(c,currency,day=day,as_of=datetime(2026,11,26),provider="test")
        self.assertEqual(eur_rate(c,"EUR",day=day,as_of=datetime(2026,11,26,tzinfo=timezone.utc),provider="test"),Decimal(1))
        c.cursor.assert_not_called()
