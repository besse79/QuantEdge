"""Forward-only observation intake. Raw feeds cannot self-certify a position."""
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
from zoneinfo import ZoneInfo

from .admission import Proof, assess, clock, evaluate, validate
from .custody import fingerprint


VENUES = dict(XNYS="NYQ", XNAS="NMS", XPAR="PAR", XAMS="AMS", XBRU="BRU",
              XLIS="LIS", BATS="BTS", XETR="GER", ARCX="PCX")
FIELDS = ("open", "high", "low", "close", "volume")


def final_quote(packet, meta, day, session, decision):
    raw, receipt, seen = packet
    if (sha256(raw).hexdigest() != receipt
            or not session.cutoff <= clock(seen) <= clock(decision)):
        raise ValueError("unavailable daily quote")
    chart, = json.loads(raw)["chart"]["result"]
    for field in ("symbol", "currency", "exchangeName", "exchangeTimezoneName"):
        if chart["meta"][field] != meta[field]:
            raise ValueError("daily identity mismatch")
    stamp, = chart["timestamp"]
    if str(datetime.fromtimestamp(stamp, ZoneInfo(meta["exchangeTimezoneName"])).date()) != day:
        raise ValueError("daily date mismatch")
    q, = chart["indicators"]["quote"]
    if any(len(q[f]) != 1 for f in FIELDS):
        raise ValueError("daily dimensions")
    bar = {f: q[f][0] for f in FIELDS}
    validate(bar)
    return dict(bar, seen=seen, digest=receipt)


def inspect_chart(raw, digest, member, seen, decision, sessions, daily=None):
    if sha256(raw).hexdigest() != digest or clock(seen) > clock(decision):
        raise ValueError("unavailable chart")
    chart, = json.loads(raw)["chart"]["result"]
    meta = chart["meta"]
    if (member["symbol"], member["currency"]) != (meta["symbol"], meta["currency"]):
        raise ValueError("listing mismatch")
    if VENUES[member["mic"]] != meta["exchangeName"]:
        raise ValueError("venue mismatch")
    zone = ZoneInfo(meta["exchangeTimezoneName"])
    calendar = {str(s.day): s for s in sessions if s.cutoff <= clock(decision)}
    days = list(calendar)[-253:]
    if len(days) != 253 or days != sorted(days):
        raise ValueError("calendar horizon")
    quotes, = chart["indicators"]["quote"]
    timestamps = chart["timestamp"]
    fields = ("open", "high", "low", "close", "volume")
    if any(len(quotes[f]) != len(timestamps) for f in fields):
        raise ValueError("quote dimensions")
    bars, rejected, visited = [], {}, set()
    for i, stamp in enumerate(timestamps):
        day = str(datetime.fromtimestamp(stamp, zone).date())
        if day not in days:
            continue
        if day in visited:
            raise ValueError("duplicate session")
        visited.add(day)
        if calendar[day].closes_at > clock(seen):
            rejected[day] = "PREMATURE"
            continue
        row = dict(member, provider="yahoo", day=day, seen=seen, digest=digest,
                   **{f: quotes[f][i] for f in fields})
        try:
            validate(row)
        except (ValueError, ArithmeticError):
            rejected[day] = "OHLCV"
            continue
        bars.append(row)
    daily_status = "NO_DAILY_RECEIPT"
    if daily is not None:
        day = days[-1]
        try:
            quote = final_quote(daily, meta, day, calendar[day], decision)
        except (ValueError, KeyError, TypeError, ArithmeticError):
            daily_status = "INVALID_DAILY_RECEIPT"
        else:
            matches = [i for i, t in enumerate(timestamps)
                       if str(datetime.fromtimestamp(t, zone).date()) == day]
            if clock(seen) >= calendar[day].closes_at and any(quotes[f][i] is not None and quotes[f][i] != quote[f]
                   for i in matches for f in FIELDS):
                bars = [b for b in bars if b["day"] != day]
                rejected[day] = daily_status = "QUOTE_CONFLICT"
            elif not any(b["day"] == day for b in bars):
                bars.append(dict(member, provider="yahoo", day=day, **quote))
                daily_status = "FULL_DAILY_BAR"
            else:
                daily_status = "MATCHED"
    bars.sort(key=lambda r: r["day"])
    missing = sorted(set(days) - {r["day"] for r in bars})
    start = str(datetime.fromtimestamp(meta["firstTradeDate"], zone).date())
    before = [day for day in missing if day < start]
    # The vendor's first date is a lead. It never establishes issuer continuity.
    if any(r["day"] < start for r in bars):
        raise ValueError("first trade contradicts chart")
    counts = Counter()
    for kind, records in chart.get("events", {}).items():
        for event in records.values():
            event_day = str(datetime.fromtimestamp(event["date"], zone).date())
            if days[0] <= event_day <= days[-1]:
                counts[kind] += 1
    result = assess(member, days, bars, decision, Proof(identity=True, calendar=True))
    result["zero_volume_days"] = [b["day"] for b in bars if b["volume"] == 0]
    result.update(bars_sha256=fingerprint(bars), as_of=days[-1], start=days[0], receipt=digest, seen=seen,
                  first_trade_hint=start, warmup=len(before), present=len(bars),
                  missing_after_listing=sorted(set(missing)-set(before)), invalid=rejected,
                  daily_status=daily_status, daily_digest=daily[1] if daily else None,
                  daily_seen=daily[2] if daily else None, event_candidates=dict(counts), execution_authorized=False)
    return result


def partition(expected, rows):
    if any(r["execution_authorized"] is not False or not r["data"] or r["upper"] is not None
           for r in rows):
        raise ValueError("only blocked observations accepted")
    return evaluate(expected, rows, manifest=False, benchmarks={})
