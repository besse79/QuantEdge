"""Research-only unadjusted Euronext exports, without proxy prices or zero-volume fills."""
import csv
from datetime import date, datetime
from functools import lru_cache
from hashlib import sha256
from io import StringIO
import re
from quantedge.calendar import exchange_sessions
from .prospective import valid_isin
from .admission import clock, validate
from .custody import fingerprint

HEADER = ["Date", "Open", "High", "Low", "Last", "Close", "Number of Shares",
          "Number of Trades", "Turnover", "vwap"]


@lru_cache(maxsize=32)
def calendar(mic, start, end):
    return exchange_sessions(mic, date.fromisoformat(start), date.fromisoformat(end))


def read_series(listing, receipt, raw, start, end, decision):
    isin, mic = listing["isin"], listing["mic"]
    if (mic not in ("XAMS", "XPAR", "XBRU", "XLIS") or not valid_isin(isin)
            or listing["currency"] != "EUR" or not listing["symbol"]
            or any(listing[k] != receipt[k] for k in ("symbol","isin","mic"))):
        raise ValueError("unexpected listing")
    url = ("https://live.euronext.com/en/ajax/AwlHistoricalPrice/getFullDownloadAjax/"
           + isin + "-" + mic + "?format=csv&decimal_separator=.&date_form=d%2Fm%2FY"
           + "&adjusted=N&startdate=" + start + "&enddate=" + end)
    sessions = calendar(mic, start, end)
    if (not sessions or str(sessions[-1].day)!=end or receipt["url"] != url
            or receipt["execution_authorized"] is not False
            or not sessions[-1].cutoff <= clock(receipt["observed_at"]) <= clock(decision)
            or sha256(raw).hexdigest() != receipt["digest"]):
        raise ValueError("invalid export provenance")
    rows = csv.reader(StringIO(raw.decode("utf-8-sig")), delimiter=";", strict=True)
    for expected in (["Historical Data"], [f"From {start} to {end}"], [isin], HEADER):
        if next(rows,None) != expected:
            raise ValueError("wrong identity, period or schema")
    required = {str(s.day) for s in sessions}
    prices, rejected = {}, {}
    previous = None
    for row in rows:
        if len(row) != len(HEADER):
            raise ValueError("malformed export")
        day, opened, high, low, last, close, volume, trades, _, _ = row
        key = str(datetime.strptime(day,"%d/%m/%Y").date())
        if key not in required or (previous and previous <= key):
            raise ValueError("non-session or repeated date")
        previous = key
        if not (re.fullmatch("[0-9]+",volume) and re.fullmatch("[0-9]+",trades)):
            rejected[key]="UNKNOWN_ACTIVITY"
            continue
        if int(volume)==0 or int(trades)==0:
            rejected[key]="NO_TRADED_BAR"
            continue
        quote=dict(open=opened,high=high,low=low,close=close,volume=int(volume))
        try:
            validate(quote)
            validate(dict(quote,close=last))
        except (ValueError, ArithmeticError):
            rejected[key]="OHLCV"
            continue
        prices[key] = quote
    return sessions,prices,rejected


def window(listing, receipt, raw, start, end, decision):
    sessions,prices,rejected = read_series(listing,receipt,raw,start,end,decision)
    if len(sessions)<253:
        raise ValueError("calendar horizon")
    days = [str(x.day) for x in sessions[-253:]]
    valid = {d:prices[d] for d in days if d in prices}
    issues = {d:rejected.get(d,"NOT_IN_EXPORT") for d in days if d not in valid}
    return dict(isin=listing["isin"], mic=listing["mic"], symbol=listing["symbol"],
                instrument_id=listing.get("mkd_candidate"), start=days[0], end=end,
                observed_at=receipt["observed_at"], receipt=fingerprint(receipt),
                series=fingerprint(valid), present=len(valid), issues=issues,
                latest=valid.get(end), basis="unadjusted", qualified=False,
                point_in_time=False, execution_authorized=False)


def review_request(listing, receipt, raw, start, end, decision, prior):
    """Create a distinct complete source window. Do not mix observations."""
    from .custody import request
    if (not listing.get("mkd_candidate") or prior["id"] != listing["mkd_candidate"]
            or any(prior[k]!=listing[k] for k in ("symbol","mic","currency"))
            or prior["execution_authorized"] is not False or prior["as_of"] != end
            or prior["upper"] is not None or not prior["data"]):
        raise ValueError("unlinked or eligible listing")
    sessions,prices,_ = read_series(listing,receipt,raw,start,end,decision)
    days = [str(x.day) for x in sessions[-253:]]
    if len(days)!=253 or days[0]!=prior["start"] or not set(days)<=prices.keys():
        raise ValueError("incomplete exchange window")
    identity={k:prior[k] for k in ("id","symbol","mic","currency")}
    bars=[dict(identity, day=d, **prices[d], seen=receipt["observed_at"],
               provider="euronext", digest=receipt["digest"]) for d in days]
    row=dict(identity, start=days[0],as_of=end,execution_authorized=False,upper=None,
             daily_status="NO_DAILY_RECEIPT",daily_digest=None,daily_seen=None,
             data=["ADJUSTMENT_UNRESOLVED","EVENT_COVERAGE_UNPROVEN","SOURCE_NOT_APPROVED"],
             warmup=0,zero_volume_days=[],missing_after_listing=[],present=len(bars),receipt=receipt["digest"],
             seen=receipt["observed_at"],bars_sha256=fingerprint(bars),event_candidates=None)
    item=request(row,fingerprint(dict(source=receipt,listing=listing,prior=prior)))
    item["evidence"].update(source="euronext",isin=listing["isin"])
    item["key"]=fingerprint(item["evidence"])
    return item,bars
