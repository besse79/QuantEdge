"""Reproducible research-only trailing selection and continuous forward execution."""
from datetime import date
from decimal import Decimal as D
from math import isclose, isfinite
from statistics import median

from quantedge.economics import POLICIES, Policy, simulate
from .registry import require

BASE = ("daily", "weekly_band", "monthly", "monthly_cost_band")
CANDIDATES = tuple(p for p in POLICIES if p.label in BASE) + tuple(
    Policy(label, clock=clock, target=D(".18"), band=D(".02"), minimum=D("25"),
           resize=D("25"), retain="hurdle", rank_gain=gap, hurdle=D(multiplier))
    for label, clock, gap, multiplier in (
        ("weekly_net", "weekly", 2, "1"),
        ("weekly_cautious", "weekly", 4, "1.5"),
        ("monthly_net", "monthly", 2, "1"),
    )
)
RULES = {p.label: p for p in CANDIDATES}


def reconcile(r):
    """Prove single debits against executed notional and both P&L partitions."""
    require(r["execution_authorized"] is False and r["tariff"] in ("stress", "adverse"),
            "research only")
    multiplier = 2 if r["tariff"] == "adverse" else 1
    n = r["trades"]
    require(type(n) is int and n >= 0 and n == sum(r[k] for k in (
        "entries", "closed_positions", "partial_sales", "additions")), "fills")
    require(0 <= r["EUR_weight"] <= r["exposure"] <= 1
            and 0 <= r["effective_positions"] <= 5 and 0 <= r["max_dd"] <= 1
            and 0 <= r["largest_close_weight"] <= 1
            and 0 <= r["rank5"] <= 1, "concentration")
    def eq(a, b):
        return isclose(a, b, abs_tol=1e-8, rel_tol=1e-10)
    notional = r["turnover"] * 500
    costs = [r[k] for k in ("fixed", "proportional", "slippage", "fx")]
    require(all(isfinite(x) and x >= 0 for x in costs) and notional >= 0
            and eq(r["fixed"], n * multiplier * .5)
            and eq(r["slippage"], notional * multiplier * .001)
            and r["fx"] <= r["slippage"] / 2 + 1e-8
            and eq(r["proportional"], notional * r["proportional_bps"] / 10000)
            and eq((r["avg_order"] or 0) * n, notional)
            and eq((r["gross_same_fills"] - r["net"]) * 500, sum(costs))
            and eq(r["closed_net_eur"] + r["open_net_eur"], r["net"] * 500)
            and eq(r["excess_equal"], r["net"] - (r["SPY"] + r["EXSA"]) / 2),
            "costs or benchmark")


def choose(rows, cutoff):
    """Use four completed quarters, including their weakest relative outcome.
    No test return or later observations enter a boundary decision.
    """
    prior = [r for r in rows if r["end"] <= cutoff]
    windows = sorted({(r["start"], r["end"]) for r in prior})[-4:]
    require(len(windows) == 4 and windows[-1][1] == cutoff and
            all(a[1] == b[0] for a, b in zip(windows, windows[1:]))
            and all(75 <= (date.fromisoformat(b)-date.fromisoformat(a)).days <= 105
                    for a, b in windows), "nonconsecutive quarters")
    prior = [r for r in prior if (r["start"], r["end"]) in windows]
    require(len({(r["panel"], r["fraction"]) for r in prior}) == 1, "mixed samples")
    indexed = {}
    for r in prior:
        reconcile(r)
        key = r["policy"], r["end"]
        require(key not in indexed and key[0] in RULES and r["tariff"] == "stress"
                and r["proportional_bps"] == 0, "training grid")
        indexed[key] = r
    require(len(indexed) == 4 * len(RULES), "missing rules")
    def criterion(label):
        sample = [indexed[label, end] for _, end in windows]
        relative = [r["excess_equal"] for r in sample]
        # Fixed research criterion, not a production threshold.
        return (median(relative) + min(relative) - max(r["max_dd"] for r in sample),
                -sum(r["turnover"] for r in sample), label)
    return max(RULES, key=criterion)


def run(ctx, panel, bounds, fractional):
    """Quarterly comparisons reset to 500. The forward ledger never resets."""
    require(len(bounds) >= 6 and list(bounds) == sorted(set(bounds))
            and type(fractional) is bool, "chronology")
    quarters, schedule = [], {}
    for i, (start, end) in enumerate(zip(bounds, bounds[1:])):
        if i >= 4:
            schedule[start] = RULES[choose(quarters, start)]
        for p in CANDIDATES:
            r = dict(panel=panel, **simulate(ctx, start, end, p, fractional, "stress"))
            reconcile(r)
            quarters.append(r)
    path = []
    for tariff, bps in [("stress", 0), ("stress", 10), ("adverse", 25)]:
        for p in (None, *CANDIDATES):
            r = simulate(ctx, bounds[4], bounds[-1], p or schedule[bounds[4]],
                         fractional, tariff, proportional_bps=bps,
                         schedule=schedule if p is None else None)
            reconcile(r)
            path.append(r)
    return dict(panel=panel, fractional=fractional, quarters=quarters,
                rules={k: p.label for k, p in schedule.items()}, continuous=path,
                execution_authorized=False, certified=False)


def validate(doc):
    """Reconstruct decisions without ever reading the next quarter's outcome."""
    require(doc["certified"] is False and doc["execution_authorized"] is False
            and type(doc["fractional"]) is bool, "research partition")
    sample = doc["quarters"]
    windows = sorted({(x["start"], x["end"]) for x in sample})
    require(len(windows) >= 5 and len(sample) == len(windows) * len(RULES)
            and all(a[1] == b[0] for a, b in zip(windows, windows[1:])), "quarter grid")
    seen, indexes = set(), {}
    for r in sample + doc["continuous"]:
        reconcile(r)
        a, b = r["start"], r["end"]
        require(r["fraction"] is doc["fractional"]
                and indexes.setdefault((a, b), (r["SPY"], r["EXSA"])) == (r["SPY"], r["EXSA"]),
                "benchmark drift")
    for r in sample:
        k = r["start"], r["policy"]
        require(k not in seen and r["policy"] in RULES and r["panel"] == doc["panel"]
                and r["tariff"] == "stress" and r["proportional_bps"] == 0,
                "quarter policy")
        seen.add(k)
    expected = {a: choose(sample, a) for a, _ in windows[4:]}
    require(expected == doc["rules"], "lookahead or changed rule")
    grid = {(p, t, b) for p in (*RULES, "walk_forward")
            for t, b in (("stress", 0), ("stress", 10), ("adverse", 25))}
    for r in doc["continuous"]:
        k = r["policy"], r["tariff"], r["proportional_bps"]
        require(k in grid and r["start"] == windows[4][0] and r["end"] == windows[-1][1],
                "forward interval")
        grid.remove(k)
    require(not grid, "incomplete stress tests")


def report(folder, panel, fractional):
    from datetime import datetime, timezone
    from .history import read
    from .registry import stamp
    digest = (folder / "walk.sha256").read_text("ascii").strip()
    archive = read(folder, digest)
    checked = stamp(archive["checked_at"])
    require(checked <= datetime.now(timezone.utc) and archive["initial_cash"] == 500,
            "cutoff")
    doc = archive["samples"][panel][str(int(fractional))]
    require(doc["panel"] == panel and doc["fractional"] is fractional
            and all(date.fromisoformat(r["end"]) <= checked.date() for r in doc["continuous"]),
            "wrong sample")
    validate(doc)
    return dict(panel=panel, fractional=fractional, decision_dates=doc["rules"],
                initial_cash=500, paths=doc["continuous"], archive_sha256=digest,
                universe={c: len(doc["universe"][c]) for c in ("EUR","USD")},
                checked_at=archive["checked_at"], certified=False,
                execution_authorized=False, status="EXPLORATORY_SURVIVOR_PANEL")
