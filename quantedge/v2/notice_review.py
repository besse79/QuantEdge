"""Reconcile a dated index change without recasting listings as approved constituents."""
from datetime import date
from .admission import clock


def reconcile_notice(*, original, fund, changes, effective, fund_date, observed,
                     session, cutoff, listings):
    as_of = date.fromisoformat(session)
    if not (date.fromisoformat(effective) <= date.fromisoformat(fund_date) <= as_of
            and as_of <= clock(cutoff).date() and clock(observed) <= clock(cutoff)):
        raise ValueError("unavailable source")
    if len(original) != len(set(original)) or len(fund) != len(set(fund)):
        raise ValueError("duplicate membership")
    if not changes or len({c["symbol"] for c in changes}) != len(changes):
        raise ValueError("ambiguous change")
    removed = {c["symbol"] for c in changes if c["action"] == "Deletion"}
    added = {c["symbol"] for c in changes if c["action"] == "Addition"}
    if (len(added) + len(removed) != len(changes) or not added or not removed
            or not removed <= set(original) or added & set(original)):
        raise ValueError("notice preconditions")
    expected = (set(original) - removed) | added
    if expected != set(fund):
        raise ValueError("residual fund conflict")
    by_symbol = {}
    seen = set()
    for listing in listings:
        symbol = listing["symbol"]
        if symbol not in expected:
            continue
        uid = listing["instrument_id"]
        start = clock(listing["valid_from"])
        captured = clock(listing["captured_at"])
        if (symbol in by_symbol or not uid or uid in seen or listing["currency"] != "USD"
                or not start <= captured <= clock(cutoff) or listing["session"] != session):
            raise ValueError("ambiguous or unavailable listing")
        seen.add(uid)
        by_symbol[symbol] = listing
    if set(by_symbol) != expected:
        raise ValueError("incomplete listing coverage")
    return dict(session=session, decision=cutoff, removed=sorted(removed), added=sorted(added),
                members=[by_symbol[k] for k in sorted(expected)], original=sorted(original),
                membership_verified=False, execution_authorized=False, paper_eligible=False)
