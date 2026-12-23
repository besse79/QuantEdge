from hashlib import sha256
import unittest
from quantedge.v2.exchange_csv import window, calendar, review_request
from quantedge.v2.custody import assess_window


class Export(unittest.TestCase):
    def setUp(self):
        self.listing=dict(symbol="SPEL.PA",currency="EUR",isin="FR0000053944",mic="XPAR",mkd_candidate="x")
        self.at="2026-12-23T08:00:00Z"
        self.start,self.end="2025-11-01","2026-12-22"
        self.url=("https://live.euronext.com/en/ajax/AwlHistoricalPrice/getFullDownloadAjax/FR0000053944-XPAR"
                  "?format=csv&decimal_separator=.&date_form=d%2Fm%2FY&adjusted=N&startdate=2025-11-01&enddate=2026-12-22")
        days=calendar("XPAR",self.start,self.end)[-253:]
        self.header=('\ufeff"Historical Data"\n"From 2025-11-01 to 2026-12-22"\nFR0000053944\n'
                     'Date;Open;High;Low;Last;Close;"Number of Shares";"Number of Trades";Turnover;vwap\n')
        self.rows=[x.day.strftime("%d/%m/%Y")+";7;9;6;8;8;20;3;160;8" for x in reversed(days)]
        self.prior=dict(id="x",symbol="SPEL.PA",mic="XPAR",currency="EUR",data=["SOURCE_NOT_APPROVED"],
                        execution_authorized=False,upper=None,as_of=self.end,start=str(days[0].day))

    def inputs(self):
        raw=(self.header+"\n".join(self.rows)).encode()
        receipt=dict(self.listing,observed_at=self.at,url=self.url,execution_authorized=False,
                     digest=sha256(raw).hexdigest())
        return self.listing,receipt,raw,self.start,self.end,self.at

    def test_isolated_review(self):
        d=window(*self.inputs())
        self.assertEqual(d["present"],253)
        self.assertFalse(d["point_in_time"] or d["qualified"] or d["execution_authorized"])
        item,bars=review_request(*self.inputs(),self.prior)
        self.assertEqual({b["provider"] for b in bars},{"euronext"})
        result=assess_window(item,bars,[],{},self.at,lookup=lambda _:None)
        self.assertFalse(result["qualified"])

    def test_zero_trades_and_invalid_range(self):
        self.rows[0]="22/12/2026;0;0;0;0;8;0;0;0;0"
        self.rows[1]="21/12/2026;7;7;6;7;8;20;2;140;7"
        d=window(*self.inputs())
        self.assertEqual(d["present"],251)
        self.assertEqual(d["issues"],{self.end:"NO_TRADED_BAR","2026-12-21":"OHLCV"})
        with self.assertRaises(ValueError):
            review_request(*self.inputs(),self.prior)

    def test_wrong_date_or_symbol(self):
        self.rows.insert(0,self.rows[0])
        with self.assertRaises(ValueError):
            window(*self.inputs())
        self.rows.pop(0)
        self.url=self.url.replace("adjusted=N","adjusted=Y")
        with self.assertRaises(ValueError):
            window(*self.inputs())

    def test_identity_change(self):
        with self.assertRaises(ValueError):
            review_request(*self.inputs(),dict(self.prior,id="y"))
