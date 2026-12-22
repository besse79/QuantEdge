"""Non-authorizing observations. Never mutate the verified membership or price feeds."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256
import gzip
import json

from .admission import clock
from .benchmark import Table, check_window, close_match
from quantedge.calendar import exchange_sessions


def conflicts(members):
    return {m["mkd_candidate"] for m in members
            if any(m[k] is not True for k in ("wiki", "dataset", "spy_proxy"))}


def block_conflicts(report, members):
    blocked = conflicts(members)
    if report["execution_authorized"] is not False or report["individual"] != 0:
        raise ValueError("diagnostic only")
    for row in report["rows"]:
        if row["id"] in blocked:
            if not row["data"] or row["upper"] is not None:
                raise ValueError("expected blocked row")
            row["data"].append("MEMBERSHIP_SOURCE_CONFLICT")
            blocked.remove(row["id"])
    if blocked:
        raise ValueError("unaccounted membership conflict")


def quote_gap(primary, html, target, cutoff):
    """Distinguish a missing Xetra quote from a closure and an unconfirmed edge."""
    day = date.fromisoformat(target)
    if day > cutoff or target in primary:
        raise ValueError("future or existing quote")
    if day not in {s.day for s in exchange_sessions("XETR", day-timedelta(days=10), day)}:
        return {"status": "SOURCE_CLOSED", "approved": False}
    table = Table()
    table.feed(html)
    if target not in table.rows or any(date.fromisoformat(k) > cutoff for k in table.rows):
        raise ValueError("secondary calendar")
    days = sorted(table.rows)
    if any(not close_match(primary[k], table.rows[k]) for k in days if k in primary):
        raise ValueError("anchor mismatch")
    sessions = [str(s.day) for s in exchange_sessions(
        "XETR", day - timedelta(days=14), day + timedelta(days=14))]
    center = sessions.index(target)
    window = sessions[center-2:center+3]
    if len(window) != 5:
        raise ValueError("incomplete exchange calendar")
    available = [k for k in window if k <= str(cutoff)]
    if not set(available).issubset(days) or any(
            k != target and k not in primary for k in available):
        raise ValueError("missing anchor")
    missing = [k for k in window if k > str(cutoff)]
    if not missing:
        check_window(primary, {k: table.rows[k] for k in window}, target)
    return dict(status="AWAITING_RIGHT_ANCHORS" if missing else "FOUR_ANCHORS",
                anchors=[k for k in available if k != target], pending=missing,
                candidate=table.rows[target], approved=False)


def event_batch(folder, now):
    events, files, seen = {}, {}, set()
    for path in sorted(folder.glob("*.json")):
        meta = json.loads(path.read_bytes())
        sec = meta["provider"] == "SEC"
        blob = path.with_suffix(".gz") if sec else path.with_suffix(".json.gz")
        raw = gzip.decompress(blob.read_bytes())
        when = clock(meta["observed_at"])
        if (when > now or str(when.date()) != folder.name
                or meta["complete"] is not False or meta["paper_eligible"] is not False
                or sha256(raw).hexdigest() != meta["sha256"]):
            raise ValueError("event provenance")
        files[path.name] = meta["sha256"]
        if sec:
            continue
        uid = meta["instrument_id"]
        if meta["provider"] != "yahoo" or uid in seen or uid != path.stem:
            raise ValueError("event source")
        seen.add(uid)
        chart, = json.loads(raw)["chart"]["result"]
        if chart["meta"]["symbol"] != meta["symbol"]:
            raise ValueError("event identity")
        for action in meta["events"]:
            k = action["kind"]
            provider_key = action["provider_key"]
            if chart["events"][k][provider_key] != action["values"]:
                raise ValueError("altered event")
            key = (uid, meta["symbol"], meta["mic"], meta["currency"], k, provider_key)
            if key in events:
                raise ValueError("duplicate event")
            events[key] = action
    if not seen:
        raise ValueError("empty batch")
    return files, events


def dividend_changes(first, second):
    groups = defaultdict(list)
    for key in sorted(first.keys() & second.keys()):
        if key[4] != "dividends":
            continue
        a, b = first[key], second[key]
        if a["effective_date"] != b["effective_date"]:
            raise ValueError("effective date changed")
        before, after = [Decimal(str(x["values"]["amount"])) for x in (a, b)]
        if before == after:
            continue
        if min(before, after) <= 0:
            raise ValueError("nonpositive revision")
        groups[key[:4]].append(dict(day=a["effective_date"], before=str(before),
                                    after=str(after), ratio=str(after / before)))
    result = []
    for identity, rows in groups.items():
        ratios = [Decimal(r["ratio"]) for r in rows]
        same = len(rows) >= 2 and max(ratios)-min(ratios) < Decimal("0.000001")
        result.append(dict(identity=identity, revisions=rows, common_multiplier=same,
                           adjustment_authorized=False, status="REQUIRE_ISSUER_AND_FX"))
    return result


def reconcile_distributions(groups, terms):
    """Explain vendor revisions without accepting implied rates as payment FX."""
    rows = []
    used = set()
    for group in groups:
        uid, symbol, mic, currency = group["identity"]
        if currency != "EUR" or group["adjustment_authorized"] is not False:
            raise ValueError("unapproved EUR observations required")
        rates = set()
        for item in group["revisions"]:
            key = (symbol, mic, item["day"])
            if key in used:
                raise ValueError("duplicate observation")
            used.add(key)
            term = terms[key]
            if (term["currency"] != "USD" or term["instrument_id"] != uid
                    or not term["source"].startswith("https://")
                    or term["kind"] not in ("dividend", "capital_repayment")):
                raise ValueError("unmatched issuer terms")
            amount, old, new = (Decimal(term[k]) for k in ("amount", "old_shares", "new_shares"))
            if not all(x.is_finite() and x > 0 for x in (amount, old, new)):
                raise ValueError("invalid terms")
            basis = amount * old / new
            pair = []
            residuals = []
            for name in ("before", "after"):
                observed = Decimal(item[name])
                if not observed.is_finite() or observed <= 0:
                    raise ValueError("invalid observation")
                rate = (observed / basis).quantize(Decimal("0.0001"))
                # Compare in EUR to half a micro-unit, retaining the residual.
                if abs(rate * basis - observed) > Decimal("0.0000005"):
                    raise ValueError("unexplained conversion")
                pair.append(str(rate))
                residuals.append(str(observed - rate * basis))
            rates.add(tuple(pair))
            rows.append(dict(symbol=symbol, mic=mic, day=item["day"], terms=term,
                             residual_eur=residuals, implied_eur_per_usd=pair, payment_fx_verified=False,
                             paper_eligible=False, adjustment_authorized=False))
        if len(rates) != 1 or len(group["revisions"]) < 2:
            raise ValueError("inconsistent conversions")
    if not used or used != set(terms):
        raise ValueError("terms partition")
    return rows
