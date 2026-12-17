"""Pure admission and uncertainty analysis. No order writer."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal as D
from math import isfinite
import re

from quantedge.factors import Observation, factor_snapshot


def clock(s):
    t = datetime.fromisoformat(s)
    if t.utcoffset() is None:
        raise ValueError("naive clock")
    return t


def validate(b):
    o, h, l, c, v = [D(str(b[k])) for k in ("open", "high", "low", "close", "volume")]
    if not all(x.is_finite() for x in (o, h, l, c, v)) or not (
        0 < l <= min(o, c) <= max(o, c) <= h and v >= 0 and v == v.to_integral_value()
    ):
        raise ValueError("OHLCV")


def composite(primary, secondary, calendar, identity, decision):
    """Never replace a primary quote. Require exact identity, scale and four overlaps."""

    if (not calendar or list(calendar) != sorted(set(calendar))
            or not all(identity.get(k) for k in ("id", "mic", "currency"))
            or identity.get("basis") not in ("raw", "split_normalized")):
        raise ValueError("identity, basis or calendar")

    def series(rows):
        out = {}
        for b in rows:
            validate(b)
            if b["day"] in out or b["day"] not in calendar:
                raise ValueError("calendar")
            if (
                any(b.get(k) != v for k, v in identity.items())
                or not isinstance(b.get("provider"), str) or not b["provider"].strip()
                or not re.fullmatch("[0-9a-f]{64}", b.get("digest") or "")
            ):
                raise ValueError("identity or basis")
            if clock(b["seen"]) > clock(decision) or (
                b.get("published_at") and clock(b["published_at"]) > clock(b["seen"])
            ):
                raise ValueError("future")
            out[b["day"]] = b
        return out

    a, b = series(primary), series(secondary)
    def providers(rows):
        return {r["provider"].strip().casefold() for r in rows.values()}

    if (not a or len(providers(a)) != 1 or len(providers(b)) > 1
            or providers(a) & providers(b)
            or {r["digest"] for r in a.values()} & {r["digest"] for r in b.values()}):
        raise ValueError("non-independent or mixed feeds")
    for d in a.keys() & b.keys():
        if a[d]["volume"] != b[d]["volume"] or any(
            abs(D(str(a[d][k])) - D(str(b[d][k]))) > D(".00001")
            for k in ["open", "high", "low", "close"]
        ):
            raise ValueError("conflict")
    for j, d in enumerate(calendar):
        if d in a:
            continue
        if (
            d not in b
            or j < 2
            or j + 2 >= len(calendar)
            or not all(
                calendar[j + i] in a and calendar[j + i] in b for i in (-2, -1, 1, 2)
            )
        ):
            raise ValueError("unanchored gap")
    return [a.get(d, b.get(d)) for d in calendar]


@dataclass(frozen=True)
class Proof:
    identity: bool = False
    calendar: bool = False
    basis: bool = False
    events: bool = False
    provenance: bool = False
    publication: bool = False
    history_at_time: bool = False
    # certified envelope on T-21 numerator and T-252 denominator, independently verified
    bounds: tuple = ()


def assess(member, calendar, bars, decision, proof):
    issues = []
    if not member["id"]:
        raise ValueError("identity")
    if proof.identity is not True:
        issues.append("IDENTITY")
    if proof.calendar is not True or not member["mic"]:
        issues.append("VENUE_CALENDAR")
    if member["currency"] not in ("EUR", "USD"):
        issues.append("CURRENCY")
    if proof.basis is not True:
        issues.append("ADJUSTMENT_UNRESOLVED")
    if proof.events is not True:
        issues.append("EVENT_COVERAGE_UNPROVEN")
    if proof.provenance is not True:
        issues.append("SOURCE_NOT_APPROVED")
    if (
        len(calendar) < 253
        or sorted(set(calendar)) != calendar
        or not bars
        or bars[-1]["day"] != calendar[-1]
    ):
        issues.append("STALE_OR_SHORT")
    window = bars[-253:]
    if len(window) < 253 or [v["day"] for v in window] != calendar[-253:]:
        issues.append("MISSING_OR_DUPLICATE")
    for b in window:
        try:
            validate(b)
        except (ValueError, ArithmeticError, KeyError):
            issues.append("OHLCV")
            break
        if any(b.get(a) != member[a] for a in ("id", "mic", "currency")):
            issues.append("BAR_IDENTITY")
            break
        if not b.get("provider") or not b.get("digest"):
            issues.append("NO_PROVENANCE")
            break
        if (
            clock(b["seen"]) > clock(decision)
            or (b.get("published_at") and clock(b["published_at"]) > clock(b["seen"]))
            or date.fromisoformat(b["day"]) > clock(decision).date()
        ):
            issues.append("NOT_AVAILABLE")
            break
    research = not set(issues) - {
        "ADJUSTMENT_UNRESOLVED",
        "EVENT_COVERAGE_UNPROVEN",
        "SOURCE_NOT_APPROVED",
    }
    score = None
    if research:
        score = factor_snapshot(
            [Observation(v["day"], float(v["close"])) for v in window], calendar[-1]
        )["momentum_12_1"]
        if not isfinite(score):
            raise ValueError("invalid score")
    pit = (
        not issues
        and proof.publication is True
        and proof.history_at_time is True
        and all(v.get("published_at") for v in window)
    )
    status = ["DATA_AVAILABLE" if research else "INCOMPLETE"]
    if research:
        status.append("RESEARCH")
    if any(i in issues for i in ("IDENTITY", "BAR_IDENTITY", "ADJUSTMENT_UNRESOLVED")):
        status.append("AMBIGUOUS")
    status.append("EXCLUDED" if issues else "PAPER_PROSPECTIVE")
    if pit:
        status.append("PIT")
    upper = None
    if not issues:
        upper = score
    elif (
        proof.bounds
        and all(
            getattr(proof, a) is True
            for a in ("identity", "basis", "calendar", "events", "provenance")
        )
        and set(issues) <= {"MISSING_OR_DUPLICATE"}
    ):
        hi, lo = map(D, proof.bounds)
        if (
            hi.is_finite()
            and lo.is_finite()
            and min(hi, lo) > 0
            and len({v["day"] for v in bars}) == len(bars)
            and all(v["day"] in calendar for v in bars)
        ):
            from math import inf, nextafter

            upper = nextafter(float(hi / lo - 1), inf)
    return {
        **member,
        "status": status,
        "data": issues,
        "score": score,
        "upper": upper,
        "strategy": [] if score is None or score > 0 else ["NONPOSITIVE_MOMENTUM"],
    }


def uncertainty(rows):
    good = sorted(
        [x for x in rows if not x["data"] and x["score"] > 0],
        key=lambda x: (-x["score"], x["id"]),
    )
    out = {}
    for n in (5, 10, 20):
        threshold = good[n - 1]["score"] if len(good) >= n else 0
        unsafe = [
            x["id"]
            for x in rows
            if x["data"]
            and (x["upper"] is None or (x["upper"] > 0 and x["upper"] >= threshold))
        ]
        out[str(n)] = dict(
            stable=not unsafe,
            cutoff=threshold,
            possible_intruders=len(unsafe),
            certified_leaders=[
                x["id"]
                for x in good[:n]
                if all(
                    r["upper"] is not None and r["upper"] < x["score"]
                    for r in rows
                    if r["data"]
                )
            ],
        )
    return out


def evaluate(
    reference, rows, *, manifest, benchmarks, held=(), pending=(), historical=False
):
    rows = [dict(x, strategy=x["strategy"][:]) for x in rows]
    if (
        not reference
        or len(reference) != len(set(reference))
        or set(reference) != {x["id"] for x in rows}
        or len(reference) != len(rows)
    ):
        raise ValueError("reference partition")
    if historical:
        rows = [
            dict(x, data=x["data"] + ["NO_PIT"], upper=None)
            if "PIT" not in x["status"]
            else dict(x)
            for x in rows
        ]
    blockers = []
    groups = defaultdict(Counter)
    if manifest is not True:
        blockers.append("UNAPPROVED_MEMBERSHIP")
    for r in rows:
        for key in ("currency", "mic", "sector"):
            g = groups[key + "/" + (r[key] or "UNKNOWN")]
            g["total"] += 1
            g["qualified"] += int(not r["data"])
            g["research"] += int("RESEARCH" in r["status"])
        if benchmarks.get(r["mic"]) is not True:
            blockers.append("BENCHMARK_" + r["mic"])
    if any("IDENTITY" in x["data"] or "BAR_IDENTITY" in x["data"] for x in rows):
        blockers.append("IDENTITY_CONFLICT")
    if any(not g["qualified"] for g in groups.values()):
        blockers.append("UNREPRESENTED_STRATUM")
    if any(not r["sector"] for r in rows):
        blockers.append("SECTOR_UNKNOWN")
    if {x["currency"] for x in rows} != {"EUR", "USD"}:
        blockers.append("MARKET_ABSENT")
    if (set(held) | set(pending)) - {x["id"] for x in rows if not x["data"]}:
        blockers.append("EXPOSED_EXCLUSION")
    u = uncertainty(rows)
    if not u["5"]["stable"]:
        blockers.append("RANK_UNCERTAIN")
    targets = sorted(
        (r for r in rows if not r["data"] and r["score"] > 0),
        key=lambda r: (-r["score"], r["id"]),
    )[:5]
    selected = {r["id"] for r in targets}
    for r in rows:
        if not r["data"] and not r["strategy"] and r["id"] not in selected:
            r["strategy"] = ["OUTSIDE_TOP5"]
        r["signal"] = (
            "SIGNAL_ELIGIBLE"
            if r["id"] in selected and not blockers
            else "SIGNAL_INELIGIBLE"
        )
    return dict(
        state="UNIVERSE_INSUFFICIENT" if blockers else "ADMITTED",
        global_blocks=sorted(set(blockers)),
        coverage=groups,
        ranks=u,
        individual=sum(not r["data"] for r in rows),
        research=sum("RESEARCH" in r["status"] for r in rows),
        rows=rows,
        execution_authorized=False,
    )


def construct(report, book, prices, day, fee, *, fractional=False):
    """Return simulation intents only. Risk checks are independent of data status."""
    from quantedge.reallocation import rebalance

    if report["global_blocks"] or report["state"] != "ADMITTED":
        return [], ["DATA_BLOCK"]
    if book.get("pending_orders"):
        return [], ["PENDING"]
    if any(r["signal"] == "SIGNAL_ELIGIBLE" and r["data"] for r in report["rows"]):
        raise ValueError("inconsistent signal")
    eligible = [
        dict(
            instrument_id=x["id"],
            momentum=x["score"],
            research_candidate=x["signal"] == "SIGNAL_ELIGIBLE",
            paper_simulation_candidate=True,
            paper_eligible=False,
        )
        for x in report["rows"]
        if not x["data"]
    ]
    if any(
        str(p["instrument_id"]) not in {x["instrument_id"] for x in eligible}
        for p in book["positions"]
    ):
        return [], ["EXPOSED_EXCLUSION"]
    try:
        orders = rebalance(
            book,
            eligible,
            prices,
            session=day,
            fee=fee,
            simulation_only=True,
            use_sale_proceeds=False,
            fractional=fractional,
        )
    except ValueError as err:
        if str(err) == "unfunded sale":
            return [], ["SALE_COST"]
        raise
    if not orders and not book["positions"]:
        return [], [
            "CAPITAL_OR_COST"
            if any(r["research_candidate"] for r in eligible)
            else "NO_SIGNAL"
        ]
    return orders, []


def risk(book, order, prices, fee):
    """Revalue at the observable fill before accepting a simulation intent."""
    qty = D(str(order["quantity"]))
    key = order["instrument_id"]
    cash = D(str(book["cash"]))
    held = {str(p["instrument_id"]): D(str(p["quantity"])) for p in book["positions"]}
    if not qty.is_finite() or qty <= 0 or qty.as_tuple().exponent < -6 or fee < 0:
        raise ValueError("quantity or fee")
    if any(
        k not in prices or not prices[k].is_finite() or prices[k] <= 0
        for k in set(held) | {key}
    ):
        return "PRICE"
    value = qty * prices[key]
    if order["side"] == "SELL":
        if qty > held.get(key, 0):
            return "SHORT"
        return "SALE_COST" if cash + value < fee else None
    if order["side"] != "BUY":
        raise ValueError("side")
    if value + fee > cash:
        return "CAPITAL"
    if key not in held and len(held) >= 5:
        return "POSITION_LIMIT"
    equity = cash + sum(q * prices[k] for k, q in held.items())
    if (held.get(key, 0) + qty) * prices[key] + fee > equity * D(".2"):
        return "EXPOSURE"
    return None
