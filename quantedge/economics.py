"""Two-market research simulation. All decisions use data through session t only."""

import math
from collections import Counter
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_DOWN
from decimal import Decimal as D
from statistics import mean, stdev
from typing import Mapping, Protocol

ZERO = D(0)
ONE = D(1)
CAP = D(".2")
MICRO = D(".000001")


class Panel(Protocol):
    """One venue group with externally verified point-in-time inputs."""

    c: str
    days: list[str]
    idx: dict[str, int]
    a: Mapping[str, object]
    scores: Mapping[int, Mapping[str, float]]
    div: Mapping[int, Mapping[str, D]]

    def price(self, key: str, index: int, column: int = 1) -> D:
        """Return EUR open (0) or close (1)."""
        ...

    def reference(self, start: int, end: int) -> float: ...


@dataclass(frozen=True)
class Tariff:
    fixed: D
    slip: D
    fx: D
    proportional: D = ZERO

    def __post_init__(self):
        if (
            any(
                not v.is_finite() or v < 0
                for v in (self.fixed, self.fx, self.slip, self.proportional)
            )
            or self.rate >= 1
        ):
            raise ValueError("invalid tariff")

    @property
    def rate(self):
        return self.slip + self.fx + self.proportional


def tariff(currency, level):
    if currency not in ("EUR", "USD"):
        raise ValueError("currency")
    fixed, slip, fx = {
        "adverse": ("1", ".002", ".001"),
        "zero": ("0", "0", "0"),
        "low": (".1", ".0005", ".0002"),
        "stress": (".5", ".001", ".0005"),
    }[level]
    return Tariff(D(fixed), D(slip), D(fx) if currency == "USD" else ZERO)


@dataclass(frozen=True)
class Policy:
    label: str
    target: D = CAP
    minimum: D = ZERO
    resize: D = ZERO
    band: D = ZERO
    clock: str = "daily"
    retain: str = "none"
    rank_gain: int = 0
    hurdle: D = ONE

    def __post_init__(self):
        if not (
            ZERO < self.target <= CAP
            and ZERO <= self.band < self.target
            and self.target + self.band <= CAP
            and min(self.minimum, self.resize) >= ZERO
            and type(self.rank_gain) is int and self.rank_gain >= 0
            and self.hurdle.is_finite() and self.hurdle >= ONE
            and (self.retain == "hurdle" or (self.rank_gain == 0 and self.hurdle == ONE))
        ):
            raise ValueError("unsafe limits")
        if self.clock not in ("daily", "weekly", "monthly") or self.retain not in (
            "none",
            "rank",
            "cost",
            "hurdle",
        ):
            raise ValueError("policy")


POLICIES = [
    Policy("daily"),
    Policy("order25", minimum=D(25)),
    Policy("resize5", resize=D(5)),
    Policy("resize25", resize=D(25)),
    Policy("band18", target=D(".18"), band=D(".02")),
    Policy("weekly", clock="weekly"),
    Policy("monthly", clock="monthly"),
    Policy("rank7", retain="rank"),
    Policy("switch_cost", retain="cost"),
    Policy("weekly_band", clock="weekly", target=D(".18"), band=D(".02")),
    Policy(
        "monthly_cost_band",
        clock="monthly",
        retain="cost",
        target=D(".18"),
        band=D(".02"),
    ),
]


def floorq(value, fraction):
    return max(value, ZERO).quantize(MICRO if fraction else ONE, rounding=ROUND_DOWN)


def active(day, previous, clock):
    if not previous or clock == "daily":
        return True
    if clock == "weekly":
        return (
            date.fromisoformat(day).isocalendar()[:2]
            != date.fromisoformat(previous).isocalendar()[:2]
        )
    return day[:7] != previous[:7]


def select(rank, scores, marks, fee, rule):
    """Apply retention only to still-positive incumbents. Reject negative signals."""
    top = rank[:5]
    if rule == "none":
        return top
    retain = sorted(
        (k for k in marks if k not in top and scores[k] > 0),
        key=lambda k: (-scores[k], k),
    )
    challengers = [k for k in reversed(top) if k not in marks]
    selected = list(top)
    for old, new in zip(retain, challengers):
        if rule == "rank":
            keep = old in rank[5:7]
        elif rule == "cost":
            # 21-session trend continuation proxy. No empirical expectation asserted.
            gain = marks[old] * D(
                str(
                    math.expm1(
                        (math.log1p(scores[new]) - math.log1p(scores[old])) * 21 / 231
                    )
                )
            )
            keep = gain <= 2 * (fee.fixed + fee.rate * marks[old])
        else:
            raise ValueError("rule")
        if keep:
            selected.remove(new)
            selected.append(old)
    return sorted(selected, key=lambda k: (-scores[k], k))


def replacement(rank, scores, marks, prices, policy, fee, fraction, budget):
    """Use a trend proxy, not a forecast. Cost both legs at the higher tariff."""
    top = rank[:5]
    incumbents = [k for k in rank[5:] if k in marks]
    challengers = [k for k in reversed(top) if k not in marks]
    picks = set(top)
    for old, new in zip(incumbents, challengers):
        qty = floorq((budget - fee.fixed) / (prices[new] * (1 + fee.rate)), fraction)
        buy = qty * prices[new]
        sell = marks[old]
        # Compare on matched notional only. No credit for expected sale proceeds.
        gain = min(buy, sell) * D(str(math.expm1(
            (math.log1p(scores[new]) - math.log1p(scores[old])) * 21 / 231)))
        friction = 2 * fee.fixed + fee.rate * (buy + sell)
        if (rank.index(old) - rank.index(new) < policy.rank_gain
                or min(buy, sell) < policy.minimum or not qty
                or gain <= policy.hurdle * friction):
            picks.remove(new)
            picks.add(old)
    return [k for k in rank if k in picks]


def decision(cash, held, prices, rank, scores, policy, fee, fraction, due, *, forbidden=()):
    """Safety exclusions override clocks, retention, order floors and bands."""
    forbidden = set(forbidden)
    rank = [k for k in rank if k not in forbidden and scores[k] > 0]
    if len(set(rank)) != len(rank):
        raise ValueError("duplicate rank")
    marks = {k: q * prices[k] for k, q in held.items()}
    equity = cash + sum(marks.values(), ZERO)
    budget = equity * policy.target
    valid = {k: v for k, v in marks.items() if k not in forbidden}
    if not due:
        # Keep positive incumbents between scheduled rebalances. Exits and exposure checks remain daily.
        picks = [k for k in valid if scores[k] > 0]
    elif policy.retain == "hurdle":
        picks = replacement(rank, scores, valid, prices, policy, fee, fraction, budget)
    else:
        picks = select(rank, scores, valid, fee, policy.retain)
    targets = {}
    for k in picks:
        q = held.get(k, ZERO)
        desired = floorq((budget - fee.fixed) / (prices[k] * (1 + fee.rate)), fraction)
        diff = (desired - q) * prices[k]
        if q and (
            not due
            or abs(diff) < policy.resize
            or (policy.band and abs(marks[k] - budget) <= equity * policy.band)
        ):
            desired = q
        if abs(diff) < policy.minimum:
            desired = q
        # The opening check may shrink a buy, never expand it.
        targets[k] = desired
    return picks, targets


def open_batch(c, fee, policy, frac, cash, held, target, marks, other, allowance, *,
               trim_buffer=ZERO):
    if not isinstance(trim_buffer, D) or trim_buffer not in (ZERO, D(".02")):
        raise ValueError("unapproved trim comparison")
    local = {k: q for k, q in held.items() if k not in other}
    foreign = sum((marks[k] * q for k, q in held.items() if k in other), ZERO)
    if (
        type(frac) is not bool
        or c not in ("EUR", "USD")
        or set(target) & set(other)
        or len(held) > 5
        or len(target) > 5
        or min(cash, allowance) < 0
        or any(
            not marks[k].is_finite() or marks[k] <= 0 for k in set(held) | set(target)
        )
        or any(
            not q.is_finite() or q != floorq(q, frac)
            for q in [*held.values(), *target.values()]
        )
    ):
        raise ValueError("invalid opening inputs")
    # Grant only unreserved, pre-decision cash. Count the other venue at its last known quote.
    reference = cash + foreign + sum((q * marks[k] for k, q in local.items()), ZERO)
    safe = max(
        ZERO,
        reference * (ONE - fee.rate)
        - len(set(target) | set(local)) * fee.fixed
        - D("1e-14"),
    )
    cap = CAP * safe
    old = dict(held)
    orders = []
    blocked = 0
    for k, q in sorted(local.items()):
        # A safety sale cannot be deferred. Once forced, leave room for
        # subsequent drift without adding another order. Never expand a target.
        limit = floorq(cap / marks[k], frac)
        if trim_buffer and q > limit:
            limit = floorq((CAP - trim_buffer) * safe / marks[k], frac)
        wanted = min(target.get(k, ZERO), limit)
        if wanted >= q:
            continue
        units = q - wanted
        value = marks[k] * (ONE - fee.rate)
        if wanted and cash + units * value - fee.fixed < len(held) * fee.fixed:
            # Cover this reduction's own cost while preserving the liquidation reserve.
            units = min(
                q,
                max(units, floorq(fee.fixed / value, frac) + (MICRO if frac else ONE)),
            )
        proceeds = units * value - fee.fixed
        cash += proceeds
        if proceeds < 0:
            allowance = max(ZERO, allowance + proceeds)
        held[k] -= units
        if not held[k]:
            del held[k]
        orders.append((k, -units))
    for k, destination in target.items():
        q = old.get(k, ZERO)
        if q >= destination or held.get(k, ZERO) < q:
            continue
        if not q and len(held) >= 5:
            blocked += 1
            continue
        provision = (len(held) + int(not q)) * fee.fixed
        budget = max(
            ZERO, min(allowance, cash - provision, cap - q * marks[k]) - fee.fixed
        )
        units = min(
            destination - q, floorq(budget / (marks[k] * (ONE + fee.rate)), frac)
        )
        if not units or units * marks[k] < max(
            policy.minimum, policy.resize if q else ZERO
        ):
            continue
        debit = units * marks[k] * (ONE + fee.rate) + fee.fixed
        cash -= debit
        allowance -= debit
        held[k] = q + units
        orders.append((k, units))
    nav = cash + sum((q * marks[k] for k, q in held.items()), ZERO)
    if not (len(held) <= 5 and cash >= len(held) * fee.fixed and allowance >= 0):
        raise ValueError("simulation invariant failed")
    if not (len(orders) == len({k for k, q in orders})):
        raise ValueError("simulation invariant failed")
    if not (all(q * marks[k] <= nav * CAP for k, q in held.items() if k not in other)):
        raise ValueError("simulation invariant failed")
    costs = sum((abs(q) * marks[k] * fee.rate + fee.fixed for k, q in orders), ZERO)
    if not (abs(nav - reference + costs) < D("1e-17")):
        raise ValueError("simulation invariant failed")
    return cash, allowance, orders, blocked


def simulate(
    ctx: Mapping[str, Panel],
    lo: str,
    hi: str,
    p: Policy,
    frac: bool,
    level: str,
    *,
    proportional_bps: int = 0,
    schedule=None,
    exclusions=None,
    trim_buffer=ZERO,
):
    """Use externally audited sessions, decimal EUR marks and dated 12-1 scores.
    Dividends accrue separately and never fund purchases. Exposure is checked
    on each venue at its opening. Overnight drift remains observable.
    """
    if type(proportional_bps) is not int or not 0 <= proportional_bps < 9900:
        raise ValueError("commission")
    if set(ctx) != {"EUR", "USD"} or set(ctx["EUR"].a) & set(ctx["USD"].a) or lo >= hi:
        raise ValueError("ambiguous windows or universe")
    for currency, x in ctx.items():
        if (
            x.c != currency
            or x.days != sorted(set(x.days))
            or x.idx != {d: i for i, d in enumerate(x.days)}
        ):
            raise ValueError("calendar")
        for d in x.days:
            if lo <= d <= hi:
                j = x.idx[d]
                if (
                    j < 252
                    or set(x.scores[j]) != set(x.a)
                    or not x.a
                    or not all(math.isfinite(z) for z in x.scores[j].values())
                ):
                    raise ValueError("incomplete scores")
                if set(x.div[j]) - set(x.a) or any(
                    not z.is_finite() or z < 0 for z in x.div[j].values()
                ):
                    raise ValueError("invalid distribution")
    currencies = ("EUR", "USD")
    from dataclasses import replace

    costs = {
        c: replace(tariff(c, level), proportional=D(proportional_bps) / 10000)
        for c in currencies
    }
    proportional = ZERO
    entered = {}
    durations = []
    sessions = sorted({d for x in ctx.values() for d in x.days if lo <= d <= hi})
    if not (all(lo in x.idx and hi in x.idx for x in ctx.values())):
        raise ValueError("simulation invariant failed")

    def quote(x, key, index, col=1):
        value = x.price(key, index, col)
        if not value.is_finite() or value <= 0:
            raise ValueError("invalid EUR mark")
        return value

    cash = D(500)
    held = {}
    pending = {}
    marks = {}
    basis = {}
    income = fixed = slip = fx = turn = ZERO
    last = peak = 500.0
    dd = 0.0
    ret = []
    pnl = []
    # Keep disposal-level statistics for compatibility. Separate complete
    # position lifetimes, including partial fills, allocated costs and accruals.
    net_flows = {}
    round_trips = []
    concentration = []
    maximum_weight = ZERO
    micro_cost = ZERO
    micro_notional = ZERO
    weights = []
    sizes = []
    eur = []
    selection = []
    gaps = []
    rank5 = []
    prev = None
    before = set()
    count = Counter()
    allowance = ZERO
    initial_label = p.label
    common = set(ctx["EUR"].days) & set(ctx["USD"].days) & set(sessions)
    if schedule and (set(schedule) - common or not all(isinstance(v, Policy) for v in schedule.values())):
        raise ValueError("invalid rule schedule")
    if exclusions and (set(exclusions) - common or any(
            set(v) - set(ctx["EUR"].a) - set(ctx["USD"].a) for v in exclusions.values())):
        raise ValueError("invalid exclusion calendar")
    for day in sessions:
        today = [c for c in currencies if day in ctx[c].idx]
        for c in today:
            x = ctx[c]
            t = x.idx[day]
            fee = costs[c]
            if day == lo:
                continue
            for k, q in held.items():
                accrued = q * x.div[t].get(k, ZERO)
                income += accrued
                net_flows[k] += accrued
            targets = pending.pop(c, None)
            # If no common decision is pending, allow only mandatory risk reductions.
            if targets is None:
                targets = {k: q for k, q in held.items() if k in x.a}
            for k in set(held) | set(targets):
                if k in x.a:
                    marks[k] = quote(x, k, t, 0)
            old = dict(held)
            cash, allowance, fills, blocked = open_batch(
                c,
                fee,
                p,
                frac,
                cash,
                held,
                targets,
                marks,
                ctx["EUR" if c == "USD" else "USD"].a,
                allowance, trim_buffer=trim_buffer,
            )
            count["slot_block"] += blocked
            for k, q in fills:
                gross = marks[k] * abs(q)
                charge = fee.fixed + gross * fee.rate
                if gross < D(5):
                    count["under_5"] += 1
                    micro_cost += charge
                    micro_notional += gross
                if q > 0:
                    count["additions" if k in old else "entries"] += 1
                    net_flows[k] = net_flows.get(k, ZERO) - gross - charge
                else:
                    count["partial_sales" if k in held else "exits"] += 1
                    net_flows[k] += gross - charge
                    if k not in held:
                        round_trips.append(net_flows.pop(k))
                turn += gross
                fixed += fee.fixed
                slip += gross * fee.slip
                fx += gross * fee.fx
                proportional += gross * fee.proportional
                if q > 0 and k not in old:
                    entered[k] = day
                if q < 0 and k not in held:
                    durations.append(
                        (
                            date.fromisoformat(day) - date.fromisoformat(entered.pop(k))
                        ).days
                    )
                count["trades"] += 1
                if q > 0:
                    basis[k] = basis.get(k, ZERO) + gross + charge
                else:
                    used = basis[k] * (-q / old[k])
                    basis[k] -= used
                    pnl.append(float(gross - charge - used))
                    if k not in held:
                        del basis[k]
        for c in today:
            x = ctx[c]
            for k in held:
                if k in x.a:
                    marks[k] = quote(x, k, x.idx[day])
        invested = sum((q * marks[k] for k, q in held.items()), ZERO)
        nav = cash + invested + income
        if cash + invested <= 0:
            raise ValueError("depleted investable equity")
        if day != lo:
            ret.append(float(nav) / last - 1)
            last = float(nav)
            peak = max(peak, last)
            dd = max(dd, 1 - last / peak)
            weights.append(float(invested / nav))
            sizes.append(len(held))
            weights_eur = [q * marks[k] for k, q in held.items()]
            if weights_eur:
                concentration.append(float(invested**2/sum(v**2 for v in weights_eur)))
                maximum_weight = max(maximum_weight, max(weights_eur)/(cash + invested))
            else:
                concentration.append(0.0)
            eur.append(
                float(
                    sum(
                        (q * marks[k] for k, q in held.items() if k in ctx["EUR"].a),
                        ZERO,
                    )
                    / nav
                )
            )
            if any(q * marks[k] > (cash + invested) * CAP for k, q in held.items()):
                count["close_drift"] += 1
        if len(today) < 2:
            continue
        if pending:
            raise ValueError("simulation invariant failed")
        # At a boundary, outstanding orders used the previous rule at this open.
        if schedule and day in schedule:
            p = schedule[day]
        forbidden = set((exclusions or {}).get(day, ()))
        scores = {k: v for x in ctx.values() for k, v in x.scores[x.idx[day]].items()}
        ranked = sorted(
            (k for k in scores if scores[k] > 0 and k not in forbidden), key=lambda k: (-scores[k], k)
        )
        top = set(ranked[:5])
        if before:
            rank5.append(len(before & top) / len(before))
        before = top
        gaps.append(
            sum(
                abs(
                    float(held.get(k, ZERO) * marks.get(k, ZERO) / (cash + invested))
                    - (0.2 if k in top else 0)
                )
                for k in top | set(held)
            )
        )
        if day == hi:
            break
        for c, x in ctx.items():
            for k in top:
                if k in x.a:
                    marks[k] = quote(x, k, x.idx[day])
        # Use the higher tariff for replacement decisions and ex ante sizing only.
        picks, targets = decision(
            cash,
            held,
            marks,
            ranked,
            scores,
            p,
            costs["USD"],
            frac,
            active(day, prev, p.clock),
            forbidden=forbidden,
        )
        prev = day
        selection.append(len(top & set(picks)) / max(1, len(top)))
        pending = {
            c: {k: q for k, q in targets.items() if k in x.a} for c, x in ctx.items()
        }
        allowance = cash
    realized_total = sum(round_trips, ZERO)
    remaining = sum(net_flows.values(), ZERO) + invested
    if (set(net_flows) != set(held) or len(round_trips) != len(durations)
            or count["trades"] != sum(count[k] for k in ("entries","additions","partial_sales","exits"))
            or abs(realized_total + remaining - (nav - 500)) > D("1e-14")):
        raise ValueError("unreconciled position cash flows")
    closed_loss = -sum((v for v in round_trips if v < 0), ZERO)
    loss = -sum(v for v in pnl if v < 0)
    downside = math.sqrt(mean(min(v, 0.0) ** 2 for v in ret))
    bench = {c: x.reference(x.idx[lo], x.idx[hi]) for c, x in ctx.items()}
    gross = last + float(fixed + slip + fx + proportional)
    years = (date.fromisoformat(hi) - date.fromisoformat(lo)).days / 365.25
    return dict(
        annualized=(last / 500) ** (1 / years) - 1 if years >= 0.999 else None,
        gross_same_fills=gross / 500 - 1,
        proportional=float(proportional),
        proportional_bps=proportional_bps,
        win_rate=sum(v > 0 for v in pnl) / len(pnl) if pnl else None,
        closed_positions=len(durations),
        entries=count["entries"],
        additions=count["additions"],
        partial_sales=count["partial_sales"],
        under_5=count["under_5"],
        under_5_friction=float(micro_cost),
        under_5_notional=float(micro_notional),
        closed_net_eur=float(realized_total),
        open_net_eur=float(remaining),
        roundtrip_win_rate=(sum(v > 0 for v in round_trips)/len(round_trips)
                            if round_trips else None),
        roundtrip_profit_factor=(float(sum(v for v in round_trips if v > 0)/closed_loss)
                                 if closed_loss else None),
        effective_positions=mean(concentration),
        largest_close_weight=float(maximum_weight),
        holding_days=mean(durations) if durations else None,
        avg_order=float(turn / count["trades"]) if count["trades"] else None,
        execution_authorized=False,
        start=lo,
        end=hi,
        policy="walk_forward" if schedule else initial_label,
        fraction=frac,
        tariff=level,
        net=last / 500 - 1,
        SPY=bench["USD"],
        EXSA=bench["EUR"],
        excess_equal=last / 500 - 1 - mean(bench.values()),
        max_dd=dd,
        sharpe=math.sqrt(252) * mean(ret) / stdev(ret)
        if len(ret) > 1 and stdev(ret)
        else None,
        sortino=math.sqrt(252) * mean(ret) / downside if downside else None,
        profit_factor=sum(v for v in pnl if v > 0) / loss if loss else None,
        turnover=float(turn / 500),
        fixed=float(fixed),
        slippage=float(slip),
        fx=float(fx),
        div=float(income),
        trades=count["trades"],
        exposure=mean(weights),
        EUR_weight=mean(eur),
        positions=mean(sizes),
        rank5=mean(rank5) if rank5 else None,
        selection=mean(selection),
        distance=mean(gaps),
        deferred_slots=count["slot_block"],
        drift_days=count["close_drift"],
    )
