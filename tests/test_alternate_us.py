from datetime import date
from hashlib import sha256
import html,json,unittest
from quantedge.calendar import exchange_sessions
from quantedge.v2.alternate_us import compare


class Alternate(unittest.TestCase):
    def setUp(self):
        self.now="2026-12-23T08:00:00Z"
        self.root="https://markets.ft.com/data/equities/"
        self.end=date(2026,12,22)
        days=exchange_sessions("XNYS",date(2025,11,1),self.end)
        self.prior=dict(id="id",symbol="X",mic="XNYS",currency="USD",daily_status="INVALID_DAILY_RECEIPT",
                        daily_digest="single",receipt="old",execution_authorized=False,upper=None,
                        start=str(days[-253].day),as_of=str(self.end))
        cfg=html.escape(json.dumps(dict(symbol="X:NYQ",currency="USD",xid="45")))
        self.page=self.packet("tearsheet/summary?s=X:NYQ",'<a config="'+cfg+'">')
        self.rows=["<tr><td>"+d.day.strftime("%A, %B %d, %Y")+"</td><td>11</td><td>12</td>"
                   "<td>9</td><td>10</td><td>100</td></tr>" for d in days]
        self.daily=self.price("2026/12/14",self.rows[-7:])
        self.var=dict(id="id",symbol="X",status="CONFLICT",substituted=False,execution_authorized=False,
                      day=str(self.end),single="single",primary="old",summary=self.page[1]["sha256"],
                      secondary=self.daily[1]["sha256"],candidate=dict(open="11",high="12",low="9",close="10",volume=100))

    def packet(self,path,text):
        raw=text.encode()
        return raw,dict(url=self.root+path,sha256=sha256(raw).hexdigest(),received=self.now)

    def price(self,start,rows):
        return self.packet("ajax/get-historical-prices?startDate="+start+"&endDate=2026/12/22&symbol=45",
                           json.dumps(dict(html="".join(rows))))

    def check(self):
        return compare(self.prior,self.var,self.page,self.daily,self.price("2025/11/01",self.rows),self.now)

    def test_isolated(self):
        d=self.check()
        self.assertEqual(d["present"],253)
        self.assertFalse(d["qualified"] or d["execution_authorized"] or d["substituted"])

    def test_revised_and_missing(self):
        self.rows[-1]=self.rows[-1].replace("100","110")
        with self.assertRaises(ValueError):
            self.check()
        self.rows.pop()
        with self.assertRaises(ValueError):
            self.check()

    def test_wrong_venue(self):
        self.prior["mic"]="XNAS"
        with self.assertRaises(ValueError):
            self.check()
