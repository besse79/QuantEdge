"""Private, read-only allocation estimates for reviewed EUR marks. Never emits executable orders."""
from datetime import date
from decimal import Decimal as D
from math import isfinite

from quantedge.economics import active, decision, floorq, tariff
from .admission import uncertainty
from .forward import CANDIDATES
from .registry import require


def estimate(report, book, marks, day, *, previous, label="monthly_net", level="stress", fractional=True):
    """Reuse the walk-forward rules. Do not spend sales or assume tomorrow's fill price."""
    def result(block=None, changes=(), **details):
        return dict(block=block, changes=list(changes), policy=label, tariff=level,
                    simulation_only=True, execution_authorized=False, **details)

    require(report["execution_authorized"] is False and type(fractional) is bool, "scope")
    if report["state"] != "ADMITTED" or report["global_blocks"]:
        return result("DATA_BLOCK")
    if book.get("pending_orders"):
        return result("PENDING")
    require(report["as_of"] == day and date.fromisoformat(day).isoformat() == day and
            (previous is None or date.fromisoformat(previous) < date.fromisoformat(day)), "decision dates")
    require(level in ("stress", "adverse"), "cost floor")
    policy, = [p for p in CANDIDATES if p.label == label]
    rows = {r["id"]: r for r in report["rows"]}
    require(len(rows) == len(report["rows"]) and rows, "partition")
    scores = {k: r["score"] for k, r in rows.items() if not r["data"]}
    require(all(type(v) in (float, int) and isfinite(v) for v in scores.values()), "scores")
    if not uncertainty(list(rows.values()))["5"]["stable"]:
        return result("RANK_UNCERTAIN")
    rank = sorted((k for k in scores if scores[k] > 0), key=lambda k: (-scores[k], k))
    if len(rank) > 5 and scores[rank[4]] == scores[rank[5]]:
        return result("TIED_CUTOFF")
    if not scores:
        return result("NO_QUALIFIED_LISTING")
    if ({k for k, r in rows.items() if r["signal"] == "SIGNAL_ELIGIBLE"} != set(rank[:5])
            or any(rows[k]["strategy"] for k in rank[:5])):
        return result("INCONSISTENT_SELECTION")
    held = {str(r["instrument_id"]): D(str(r["quantity"])) for r in book["positions"]}
    require(len(held) == len(book["positions"]) <= 5 and all(
        q.is_finite() and q > 0 and q == floorq(q, fractional) for q in held.values()), "positions")
    if set(held) - scores.keys():
        return result("EXPOSED_EXCLUSION")
    cash = D(str(book["cash"]))
    require(cash.is_finite() and cash >= 0, "cash")
    prices, fees = {}, {}
    for key in set(rank[:5]) | set(held):
        mark = marks.get(key)
        if not mark or mark["as_of"] != day or mark["currency"] != "EUR":
            return result("EUR_MARK_REQUIRED")
        px = D(str(mark["value"]))
        require(px.is_finite() and px > 0 and rows[key]["currency"] in ("EUR", "USD"), "price")
        prices[key] = px
        fees[key] = tariff(rows[key]["currency"], level)
    equity = cash + sum(q * prices[k] for k, q in held.items())
    require(equity > 0, "equity")
    due = active(day, previous, policy.clock)
    _, targets = decision(cash, held, prices, rank, scores, policy, tariff("USD", level), fractional, due)
    changes, deferred = [], []
    available, slots = cash, 5 - len(held)
    # Trim exposure daily, even when the ordinary rebalance clock is closed.
    for k in sorted(held):
        px, fee = prices[k], fees[k]
        cap = floorq(equity * D(".20") / px, fractional)
        quantity = held[k] - min(cap, targets.get(k, D(0)))
        if quantity <= 0:
            continue
        cost = fee.fixed + px * quantity * fee.rate
        available -= max(D(0), cost - px * quantity)
        if available < 0:
            return result("SALE_COST")
        changes.append(dict(id=k, side="SELL", quantity=quantity, cost_eur=cost))
    for k in rank[:5]:
        if k not in targets:
            continue
        px, fee = prices[k], fees[k]
        delta = targets[k] - held.get(k, D(0))
        if delta <= 0:
            continue
        qty = min(delta, floorq((available - fee.fixed) / (px * (1 + fee.rate)), fractional))
        if (k not in held and not slots) or qty <= 0 or qty * px < policy.minimum:
            deferred.append(k)
            continue
        cost = fee.fixed + qty * px * fee.rate
        require((qty + held.get(k, D(0))) * px + cost <= equity * D(".20"), "exposure")
        available -= qty * px + cost
        require(available >= 0, "overcommit")
        slots -= int(k not in held)
        changes.append(dict(id=k, side="BUY", quantity=qty, cost_eur=cost))
    return result(changes=changes, cash_after_reservations=available, due=due,
                  deferred=deferred, equity=equity,
                  cost_eur=sum((r["cost_eur"] for r in changes), D(0)))
