"""Non-authorizing per-market evidence for the independent benchmark review."""
from collections import Counter
from datetime import date, timedelta
from hashlib import sha256
import json

from quantedge.calendar import exchange_sessions
from quantedge.mkd_history import load_paper_history
from quantedge.paper_benchmark import resolve_benchmarks


def partition(required, native, bars):
    by_day = {bar["day"]: bar for bar in bars}
    if len(by_day) != len(bars) or not set(by_day) <= native:
        raise ValueError("unexpected or repeated benchmark session")
    common = required & native
    available = common & set(by_day)
    counts = Counter(by_day[day]["quality_status"] for day in available)
    return dict(required=len(required), observed=len(available),
                source_closed=sorted(map(str, required - native)),
                missing=sorted(map(str, common - available)),
                quality=dict(counts), validated=counts["valid"])


def inspect_venues(db, policy, evidence, now):
    end = date.fromisoformat(evidence["as_of"])
    start = end - timedelta(days=550)
    if not 1 <= (now.date() - end).days <= 14:
        raise ValueError("stale benchmark reference")
    cache, result = {}, {}
    markets = {(r["mic"], r["currency"]) for r in evidence["instruments"]}
    for mic, currency in sorted(markets):
        identity = resolve_benchmarks(db, policy, market_mic=mic, currencies=[currency],
                                      as_of=now)[currency].identity
        venue = identity["mic"]
        key = (identity["instrument_id"], venue, currency, identity["provider"])
        if key not in cache:
            native = {s.day: s.closes_at for s in exchange_sessions(venue, start, end)}
            bars = load_paper_history(
                db, instrument_id=key[0], provider=key[3], currency=currency,
                start=start, end=max(native), as_of=now, session_closes=native,
                end_session_close=native[max(native)], allow_staged_simulation=True)
            cache[key] = (set(native), bars)
        native, bars = cache[key]
        required = {s.day for s in exchange_sessions(mic, start, end)}
        coverage = partition(required, native, bars)
        reasons = []
        if coverage["source_closed"]:
            reasons.append("CROSS_VENUE_CLOSURE")
        if coverage["missing"]:
            reasons.append("MISSING_QUOTE")
        if coverage["validated"] != coverage["observed"]:
            reasons.append("UNVERIFIED_QUOTES")
        if "BENCHMARK_" + mic in evidence["global_blocks"]:
            reasons.append("BENCHMARK_NOT_APPROVED")
        payload = dict(market=mic, listing=key, required=sorted(required),
                       policy=policy["sha256"], report=evidence["report_sha256"], bars=bars)
        digest = sha256(json.dumps(payload, sort_keys=True, default=str,
                                    allow_nan=False).encode()).hexdigest()
        result[mic + "/" + currency] = dict(
            symbol=identity["symbol"], source_mic=venue, instrument_id=key[0],
            start=str(start), end=str(end), coverage=coverage, reasons=reasons,
            evidence_sha256=digest, execution_authorized=False)
    return result
