"""Secondary complete windows for investigating invalid US daily observations only."""
from datetime import date
from hashlib import sha256
import html
import json
import re
from .admission import clock
from .benchmark import Table
from .custody import fingerprint
from quantedge.calendar import exchange_sessions


def checked(packet, url, decision, cutoff):
    raw, receipt = packet
    if (receipt["url"] != url or receipt["sha256"] != sha256(raw).hexdigest()
            or not cutoff <= clock(receipt["received"]) <= clock(decision)):
        raise ValueError("unavailable document")
    return raw.decode("utf8")


def compare(prior, variance, summary, daily, history, decision):
    symbol=prior["symbol"]
    if (prior["mic"]!="XNYS" or prior["currency"]!="USD" or not re.fullmatch("[A-Z.-]+",symbol)
            or prior["execution_authorized"] is not False or prior["upper"] is not None
            or prior["daily_status"]!="INVALID_DAILY_RECEIPT" or prior["id"]!=variance["id"]
            or variance["status"]!="CONFLICT" or variance["symbol"]!=symbol
            or variance["execution_authorized"] is not False or variance["substituted"] is not False
            or variance["day"]!=prior["as_of"] or variance["single"]!=prior["daily_digest"]
            or variance["primary"]!=prior["receipt"]):
        raise ValueError("unexpected review context")
    end=date.fromisoformat(prior["as_of"])
    start=date.fromisoformat(prior["start"])
    sessions=exchange_sessions("XNYS",start,end)
    if len(sessions)!=253 or sessions[-1].day!=end or end!=date(2026,12,22):
        raise ValueError("calendar horizon")
    market=symbol+":NYQ"
    root="https://markets.ft.com/data/equities/"
    page=checked(summary,root+"tearsheet/summary?s="+market,decision,sessions[-1].cutoff)
    configs=[json.loads(html.unescape(c)) for c in re.findall(r'config="([^"]+)"',page)
             if 'xid' in c and 'symbol' in c]
    codes={c["xid"] for c in configs if c.get("symbol")==market and c.get("currency")=="USD"}
    if len(codes)!=1 or not re.fullmatch("[0-9]+",next(iter(codes))):
        raise ValueError("ambiguous secondary listing")
    code,=codes
    if summary[1]["sha256"]!=variance["summary"] or daily[1]["sha256"]!=variance["secondary"]:
        raise ValueError("wrong comparison")
    tables=[]
    for packet,day in ((daily,"2026/12/14"),(history,"2025/11/01")):
        url=root+"ajax/get-historical-prices?startDate="+day+"&endDate=2026/12/22&symbol="+code
        data=checked(packet,url,decision,sessions[-1].cutoff)
        table=Table()
        table.feed(json.loads(data)["html"])
        expected={str(s.day) for s in exchange_sessions("XNYS",date.fromisoformat(day.replace("/","-")),end)}
        if set(table.rows)!=expected or any(v["volume"]<=0 for v in table.rows.values()):
            raise ValueError("secondary calendar or activity")
        tables.append(table.rows)
    recent,full=tables
    if recent[str(end)]!=variance["candidate"] or any(full[k]!=v for k,v in recent.items()):
        raise ValueError("secondary revision")
    series={str(s.day):full[str(s.day)] for s in sessions}
    return dict(symbol=symbol,id=prior["id"],present=len(series),series=fingerprint(series),
                history=history[1],variance=fingerprint(variance),basis="UNVERIFIED",
                qualified=False,execution_authorized=False,substituted=False)
