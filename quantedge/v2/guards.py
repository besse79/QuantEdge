"""Research gates. No database or production order route."""

import re
from datetime import timedelta
from decimal import Decimal as D

from quantedge.calendar import exchange_sessions

from .admission import Proof, assess, clock, construct, evaluate, risk


def qualify(member, sessions, bars, decision, proof):
    """Derive a closed window from the venue schedule, never from observed bar count."""
    now = clock(decision)
    history = [s for s in sessions if s.cutoff <= now]
    calendar = [str(s.day) for s in history]
    if len(history) < 253 or sessions[-1].day < now.date():
        raise ValueError("calendar horizon")
    window = history[-253:]
    actual = exchange_sessions(member["mic"], window[0].day, now.date())
    if window != [s for s in actual if s.cutoff <= now]:
        raise ValueError("inconsistent sessions")
    by_day = {str(s.day): s for s in window}
    subset = [b for b in bars if b["day"] in by_day]
    for b in subset:
        end = by_day[b["day"]].closes_at
        if (
            clock(b["seen"]) < end
            or b.get("published_at")
            and clock(b["published_at"]) < end
        ):
            raise ValueError("premature EOD")
        if not re.fullmatch("[0-9a-f]{64}", b["digest"]):
            raise ValueError("digest")
    # Unattested external envelopes must never suppress a missing leader.
    safe = Proof(
        proof.identity,
        proof.calendar,
        proof.basis,
        proof.events,
        proof.provenance,
        proof.publication,
        proof.history_at_time,
    )
    return assess(member, calendar, subset, decision, safe)


def rank(universe, rows, *, manifest, benchmarks, book, historical=False):
    if any(
        any(r[k] != universe[r["id"]][k] for k in ("currency", "mic", "sector"))
        for r in rows
    ):
        raise ValueError("reference mismatch")
    report = evaluate(
        list(universe),
        rows,
        manifest=manifest,
        benchmarks=benchmarks,
        held=[str(p["instrument_id"]) for p in book["positions"]],
        pending=[str(p["instrument_id"]) for p in book.get("pending_orders", [])],
        historical=historical,
    )
    scores = sorted(
        [x["score"] for x in rows if not x["data"] and x["score"] > 0], reverse=True
    )
    if len(scores) > 5 and scores[4] == scores[5]:
        report["global_blocks"].append("TIED_CUTOFF")
        report["state"] = "UNIVERSE_INSUFFICIENT"
        for r in report["rows"]:
            r["signal"] = "SIGNAL_INELIGIBLE"
    return report


def budget(book, orders, prices, fee):
    """Check all intents together without borrowing expected proceeds."""
    if not fee.is_finite() or fee < 0:
        raise ValueError("fee")
    positions = book["positions"]
    held = {str(p["instrument_id"]): D(str(p["quantity"])) for p in positions}
    cash = D(str(book["cash"]))
    if (
        len(held) != len(positions)
        or not cash.is_finite()
        or cash < 0
        or any(not v.is_finite() or v <= 0 for v in held.values())
    ):
        raise ValueError("invalid ledger")
    if len({o["event_id"] for o in orders}) != len(orders) or len(
        {o["instrument_id"] for o in orders}
    ) != len(orders):
        raise ValueError("duplicate intent")
    buys = set()
    for order in orders:
        issue = risk(book, order, prices, fee)
        if issue:
            return issue
        key = order["instrument_id"]
        value = D(str(order["quantity"])) * prices[key]
        if order["side"] == "BUY":
            cash -= value + fee
            buys.add(key)
        else:
            cash -= max(D(0), fee - value)
    if cash < 0:
        return "AGGREGATE_CAPITAL"
    if len(set(held) | buys) > 5:
        return "AWAIT_SALE"
    return None


def opening(mic, signal, submitted, session, available, asof):
    dates = exchange_sessions(mic, signal, signal + timedelta(days=12))
    if len(dates) < 2 or dates[0].day != signal or dates[1] != session:
        raise ValueError("next session")
    if (
        not dates[0].cutoff
        <= submitted
        < session.opens_at
        < session.closes_at
        <= available
        <= asof
    ):
        raise ValueError("opening chronology")


def plan(report, book, prices, day, fee, *, fractional=False):
    if report["execution_authorized"] is not False:
        raise ValueError("simulation only")
    orders, issues = construct(report, book, prices, day, fee, fractional=fractional)
    if issues:
        return [], issues
    issue = budget(book, orders, prices, fee)
    return ([], [issue]) if issue else (orders, [])
