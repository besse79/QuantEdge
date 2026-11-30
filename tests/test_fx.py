import unittest
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal
from unittest.mock import MagicMock
from quantedge.fx import eur_rate, convert_to_eur

class FxTests(unittest.TestCase):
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
