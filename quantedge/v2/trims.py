"""Paired exposure reductions on an unchanged, earlier decision schedule."""
from decimal import Decimal as D

from quantedge.economics import simulate
from .forward import RULES, reconcile, validate
from .registry import require


def paired(ctx, doc):
    validate(doc)
    require(doc["universe"] == {k: sorted(v.a) for k, v in ctx.items()}, "composition")
    schedule = {day: RULES[label] for day, label in doc["rules"].items()}
    output = []
    for source in doc["continuous"]:
        if source["policy"] != "walk_forward":
            continue
        def path(buffer):
            result = simulate(ctx, source["start"], source["end"], schedule[source["start"]],
                              doc["fractional"], source["tariff"], schedule=schedule,
                              proportional_bps=source["proportional_bps"], trim_buffer=buffer)
            reconcile(result)
            return result
        require(path(D(0)) == source, "baseline is not reproducible")
        output.append(path(D(".02")))
    return output


def compare(base, rows):
    original = [row for row in base["paths"] if row["policy"] == "walk_forward"]
    require(len(original) == len(rows) == 3, "incomplete comparison")
    pairs = []
    for old, new in zip(original, rows):
        reconcile(new)
        require(new["fraction"] is base["fractional"] and
                all(old[k] == new[k] for k in ("start", "end", "tariff", "proportional_bps",
                                              "SPY", "EXSA", "policy")), "wrong baseline")
        for r in (old, new):
            require(type(r["under_5"]) is int and 0 <= r["under_5"] <= r["trades"]
                    and 0 <= r["under_5_notional"] <= 5*r["under_5"]
                    and 0 <= r["under_5_friction"] <= (r["gross_same_fills"]-r["net"])*500+1e-8,
                    "small order accounting")
        pairs.append(dict(original=old, buffered=new))
    return pairs


def report(folder, panel, fractional):
    from datetime import datetime, timezone
    from .forward import report as baseline
    from .history import read
    from .registry import stamp
    digest = (folder / "trim.sha256").read_text("ascii").strip()
    doc = read(folder, digest)
    base = baseline(folder, panel, fractional)
    require(doc["baseline"] == base["archive_sha256"] and
            stamp(base["checked_at"]) <= stamp(doc["checked_at"]) <= datetime.now(timezone.utc),
            "baseline checksum or receipt")
    sample = doc["samples"][panel][str(int(fractional))]
    require(sample["panel"] == panel and sample["fractional"] is fractional, "panel")
    return dict(panel=panel, fractional=fractional, initial_cash=500, limit=.20, reduction_target=.18,
                decision_dates=base["decision_dates"], pairs=compare(base, sample["rows"]),
                archive_sha256=digest, baseline=doc["baseline"], checked_at=doc["checked_at"],
                status="EXPLORATORY_SURVIVOR_PANEL", certified=False, execution_authorized=False)
