"""Reconcile a non-authorizing two-venue cost experiment before presenting results."""

from datetime import date, datetime, timezone
from math import isclose, isfinite
from statistics import median

from quantedge.economics import POLICIES
from .history import read
from .registry import require, stamp

PANEL = ("prior", "new24", "expanded")
QUARTERS = tuple(f"Q{i}" for i in range(1, 9))
WINDOWS = QUARTERS + ("dev", "validation", "test12", "24m")
RULES = tuple(p.label for p in POLICIES)
FIELDS = (
    "net", "gross_same_fills", "max_dd", "trades", "fixed", "fx", "slippage",
    "exposure", "turnover", "entries", "closed_positions", "partial_sales", "additions",
    "under_5", "under_5_notional", "under_5_friction", "open_net_eur", "closed_net_eur",
    "effective_positions", "largest_close_weight", "EUR_weight", "SPY", "EXSA",
)
COUNTS = ("trades", "entries", "closed_positions", "partial_sales", "additions", "under_5")


def validate(row):
    require(row["tariff"] == "stress" and row["proportional_bps"] == 0
            and row["execution_authorized"] is False and type(row["fraction"]) is bool,
            "incompatible experiment")
    require(all(type(row[k]) in (int, float) and isfinite(row[k]) for k in FIELDS)
            and all(type(row[k]) is int and row[k] >= 0 for k in COUNTS), "numeric fields")
    n = row["trades"]
    require(n == sum(row[k] for k in COUNTS[1:-1])
            and 0 <= row["entries"] - row["closed_positions"] <= 5
            and 0 <= row["EUR_weight"] <= row["exposure"] <= 1
            and 0 <= row["effective_positions"] <= 5
            and 0 <= row["max_dd"] <= 1
            and 0 <= row["largest_close_weight"] <= 1
            and 0 <= row["under_5"] <= n and 0 <= row["under_5_notional"] <= 5*row["under_5"]
            and row["turnover"] >= 0, "position metrics")
    friction = row["fixed"] + row["fx"] + row["slippage"]

    def same(a, b):
        return isclose(a, b, rel_tol=1e-10, abs_tol=1e-8)

    require(row["fixed"] == 0.5*n
            and same(row["slippage"], 0.5*row["turnover"])
            and 0 <= row["fx"] <= row["slippage"]/2 + 1e-8
            and 0.5*row["under_5"] <= row["under_5_friction"] <= friction+1e-8
            and same(500*(row["gross_same_fills"] - row["net"]), friction)
            and same(row["open_net_eur"]+row["closed_net_eur"], 500*row["net"]),
            "unreconciled costs")


def summarize(doc, policy, fractional):
    require(policy in RULES and type(fractional) is bool, "policy")
    checked = stamp(doc["checked_at"])
    require(checked <= datetime.now(timezone.utc) and doc["execution_authorized"] is False
            and doc["certified"] is False and doc["initial_cash"] == 500, "status")
    counts = {}
    seen = set()
    for c in ("EUR", "USD"):
        parts = [doc["universe"][p][c] for p in PANEL]
        left, right, all_keys = map(set, parts)
        require(all(len(p) == len(set(p)) and p for p in parts)
                and not (left & right) and left | right == all_keys and not (seen & all_keys),
                "panel overlap")
        seen.update(all_keys)
        counts[c] = dict(zip(PANEL, map(len, parts)))
    index, periods, references = {}, {}, {}
    for r in doc["paths"]:
        validate(r)
        stage = r["stage"]
        key = (r["panel"], r["policy"], r["fraction"], stage)
        interval = date.fromisoformat(r["start"]), date.fromisoformat(r["end"])
        comparison = (r["SPY"], r["EXSA"])
        require(stage in WINDOWS and r["panel"] in PANEL and r["policy"] in RULES
                and key not in index and interval[0] < interval[1] <= checked.date()
                and periods.setdefault(stage, interval) == interval
                and references.setdefault(stage, comparison) == comparison, "window")
        index[key] = r
    require(len(index) == len(PANEL)*len(WINDOWS)*len(RULES)*2, "incomplete matrix")
    require(all(periods[a][1] == periods[b][0] for a, b in zip(QUARTERS, QUARTERS[1:])),
            "overlap or gap")
    for stage, first, last in [("dev",1,2), ("validation",3,4), ("test12",5,8), ("24m",1,8)]:
        require(periods[stage] == (periods[f"Q{first}"][0], periods[f"Q{last}"][1]), "phase")

    panels = {}
    for panel in PANEL:
        rows = {s: {k: index[panel,policy,fractional,s][k] for k in ("start","end",*FIELDS)}
                for s in WINDOWS}
        net = [rows[s]["net"] for s in QUARTERS]
        panels[panel] = dict(windows=rows, profitable_quarters=sum(v>0 for v in net),
                             worst_quarter=min(net), median_quarter=median(net))
    return dict(policy=policy, fractional=fractional, checked_at=doc["checked_at"],
                panels=panels, counts=counts, policies=RULES, paths=len(index),
                initial_cash_eur=500, execution_authorized=False, certified=False,
                limitations=["SURVIVOR_SELECTION", "INCOMPLETE_ACTION_COVERAGE",
                             "REUSED_HOLDOUT", "INDEPENDENT_WINDOW_INITIALIZATION"])


def report(folder, policy, fractional):
    digest = (folder/"current.sha256").read_text("ascii").strip()
    return dict(summarize(read(folder, digest), policy, fractional), archive_sha256=digest)
