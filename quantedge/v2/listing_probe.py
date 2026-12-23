"""Non-bookable Euronext listing queue. No creation of permanent identities."""
from hashlib import sha256
import json
import re
from .intake import VENUES
from .admission import clock
from .custody import fingerprint


from .prospective import valid_isin, name
from .intake import inspect_chart


def read(meta, raw, expected, isin, earliest, decision):
    if (meta["url"] != expected or meta["isin"] != isin or meta["execution_authorized"] is not False
            or sha256(raw).hexdigest() != meta["digest"]
            or not clock(earliest) <= clock(meta["observed_at"]) <= clock(decision)):
        raise ValueError("unavailable or altered receipt")
    return json.loads(raw)


def examine(row, search, chart, earliest, decision):
    symbol, isin, mic = row["symbol"], row["isin"], row["mic"]
    if (row.get("mkd_candidate") or not valid_isin(isin) or row["currency"] != "EUR"
            or mic not in {"XPAR","XBRU","XLIS","XAMS"} or not re.fullmatch("[A-Z0-9.-]+",symbol)):
        raise ValueError("outside candidate scope")
    base = "https://query1.finance.yahoo.com/"
    hits = read(*search,base+"v1/finance/search?q="+isin+"&quotesCount=10&newsCount=0",
                isin,earliest,decision)["quotes"]
    packet = read(*chart,base+"v8/finance/chart/"+symbol+"?range=2y&interval=1d&events=div%2Csplits",
                  isin,earliest,decision)
    if chart[0]["symbol"] != symbol or chart[0]["mic"] != mic:
        raise ValueError("wrong chart target")
    entry, = packet["chart"]["result"]
    meta = entry["meta"]
    blockers = []
    exchange = VENUES[mic]
    matches = [q for q in hits if q.get("exchange") == exchange and q.get("symbol") == symbol]
    if len(matches) != 1 or matches[0].get("quoteType") != "EQUITY":
        blockers.append("UNRESOLVED_ISIN_SEARCH")
    elif not matches[0].get("longname") or matches[0]["longname"] != meta.get("longName"):
        blockers.append("ISSUER_NAME_MISMATCH")
    zones = dict(XPAR="Europe/Paris",XBRU="Europe/Brussels",XAMS="Europe/Amsterdam",XLIS="Europe/Lisbon")
    expected = dict(symbol=symbol,currency="EUR",exchangeName=exchange,instrumentType="EQUITY",
                    exchangeTimezoneName=zones[mic])
    if any(meta.get(k) != v for k,v in expected.items()):
        blockers.append("CHART_MISMATCH")
    if not name(row["issuer"]) or name(row["issuer"]) != name(meta.get("longName")):
        short = re.sub(r"\s+(?:S\.?A|N\.?V|PLC)\.?$", "", str(meta.get("longName") or "").upper())
        blockers.append("LEGAL_SUFFIX_REVIEW" if name(short) and name(short) == name(row["issuer"])
                        else "DIRECTORY_NAME_REVIEW")
    if len(entry.get("timestamp") or []) < 253:
        blockers.append("SHORT_FEED")
    return dict(isin=isin,symbol=symbol,mic=mic,issuer=row["issuer"],provider_name=meta.get("longName"),
                digest=fingerprint([row,search[0],chart[0]]),blockers=blockers,
                state="INVESTIGATE" if blockers else "REVIEW_IDENTITY",
                identity_approved=False,execution_authorized=False)


def stage(row, search, chart, daily, earliest, decision, sessions):
    """The directory key is strictly local. No instrument_id or investable scores."""
    result = examine(row, search, chart, earliest, decision)
    if "CHART_MISMATCH" in result["blockers"]:
        return result
    key = row["isin"]+"@"+row["mic"]
    member = dict(id=key, symbol=row["symbol"], mic=row["mic"], currency="EUR", sector=None)
    meta, raw = chart
    extra = None
    if daily is not None:
        receipt, body = daily
        if (receipt["mic"] != member["mic"] or receipt["symbol"] != member["symbol"]
                or receipt["isin"] != row["isin"] or receipt["execution_authorized"] is not False
                or clock(receipt["observed_at"]) < clock(earliest)):
            raise ValueError("unlinked session")
        extra = body, receipt["digest"], receipt["observed_at"]
    summary = inspect_chart(raw,meta["digest"],member,meta["observed_at"],decision,sessions,extra)
    if summary["execution_authorized"] is not False or summary["upper"] is not None:
        raise ValueError("unexpected eligibility")
    result["window"] = {k:summary[k] for k in ("as_of","start","bars_sha256","present","warmup",
                                              "daily_status","missing_after_listing","daily_digest","zero_volume_days")}
    result["window"]["blockers"] = sorted(set(summary["data"]) | {"IDENTITY","SECTOR_UNKNOWN"})
    if summary["zero_volume_days"]:
        result["window"]["blockers"].append("REVIEW_ACTIVITY")
    return result
