"""Diagnostic-only review of immutable action revisions and price bases."""

import json
import re
from collections import Counter
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP
from decimal import Decimal as D
from hashlib import sha256

from .registry import encoded, lock, require, stamp, visible

# Eight float32 epsilons on the price-relative residual. This is a feed
# consistency test, never a settlement tolerance or economic proof.
EPS = D(8) / D(2**23)


def positive(value):
    v = D(str(value))
    require(v.is_finite() and v > 0, "nonpositive value")
    return v


def inspect(event, row, at):
    verdict = row["verdict"]
    price = row["price"]
    require(row["authorized"] is False and type(row["in_scope"]) is bool, "permission")
    require(event["status"] in {"CANDIDATE", "AMBIGUOUS"}, "already reviewed")
    require(
        all(event[k] == row[k] for k in ("event_id", "symbol", "digest"))
        and row["provider_day"] == event["effective"],
        "revision mismatch",
    )
    require(
        date.fromisoformat(price["previous_day"])
        < date.fromisoformat(event["effective"]),
        "chronology",
    )
    require(
        stamp(event["available_at"]) <= stamp(at)
        and stamp(verdict["evidence_at"]) <= stamp(at),
        "later evidence",
    )
    before, adj_before, after, adj_after = [
        positive(price[k])
        for k in ("close_before", "adj_before", "close_after", "adj_after")
    ]
    flags = []
    if not row["in_scope"]:
        flags.append("OUTSIDE_UNIVERSE")
    if "resolution" in event:
        require(
            verdict["cash_credit_permitted"] is False
            and verdict["economic_value_qualified"] is False,
            "unapproved cash",
        )
        kind = event["resolution"]
        require(
            kind == verdict["resolution"]
            and event["source_terms"] == verdict["source_terms"],
            "conflicting terms",
        )
        amount = positive(event["amount"])
        require(amount == positive(verdict["amount"]), "amount revision")
        implied = before - adj_before * after / adj_after
        require(
            abs(amount - implied) <= EPS * before and implied > EPS * before,
            "unconfirmed adjusted basis",
        )
        flags.append("CASH_ALREADY_IN_ADJUSTED_CLOSE")
        if kind in {"EXACT", "THREE_DECIMAL_CANDIDATE"}:
            day, value, record, payment = event["source_terms"]
            require(
                (day, record, payment)
                == (event["effective"], event["record"], event["payment"]),
                "dates",
            )
            nominal = positive(value)
            if kind == "EXACT":
                require(nominal == amount, "amount")
            else:
                require(
                    nominal != amount
                    and nominal.quantize(D(".001"), rounding=ROUND_HALF_UP) == amount,
                    "rounding",
                )
                flags.append(
                    "ROUNDED_FEED_ONLY"
                    if abs(nominal - implied) > EPS * before
                    else "INDISTINGUISHABLE"
                )
        if (
            kind == "HISTORICAL_SYMBOL_CONFLICT"
            or verdict.get("disposition") == "REJECT_OTHER_ISSUER"
        ):
            flags.append("FOREIGN_IDENTITY")
    else:
        require(
            verdict["adjustment_permitted"] is False
            and verdict["share_terms_permitted"] is False,
            "unapproved transformation",
        )
        kind = "RATIO"
        require(
            verdict["factor"] == event["source_terms"]["provider_ratio"],
            "factor mismatch",
        )
        if verdict["complex"] is not False:
            flags.append("COMPLEX_LEGS")
        if verdict["adjacent_scale_corroborated"] is not True:
            flags.append("SCALE_UNCONFIRMED")
    return dict(resolution=kind, flags=flags)


def bind(db, body, expected_sha256, at):
    """Atomic full-partition import. A new review never replaces an old one."""
    require(sha256(body).hexdigest() == expected_sha256, "review digest")
    require(stamp(at) <= datetime.now(timezone.utc), "future review")
    rows = json.loads(body)
    with db.transaction():
        lock(db)
        events = {e["event_id"]: e for e in visible(db, at)}
        require(
            rows
            and len(rows) == len(events)
            and {r["event_id"] for r in rows} == events.keys(),
            "partition",
        )
        counts = Counter()
        flags = Counter()
        versions = []
        for row in rows:
            e = events[row["event_id"]]
            v = inspect(e, row, at)
            counts[v["resolution"]] += 1
            flags.update(v["flags"])
            versions.append([e["event_id"], e["revision"], e["digest"]])
        result = dict(
            as_of=at,
            review_sha256=expected_sha256,
            revision_sha256=sha256(encoded(sorted(versions)).encode()).hexdigest(),
            total=len(rows),
            counts=dict(counts),
            flags=dict(flags),
            execution_authorized=False,
            cash_credit_permitted=False,
            adjustment_permitted=False,
            point_in_time=False,
        )
        db.execute(
            """INSERT INTO qe_events.diagnostics(digest,as_of,summary)
                   VALUES(%s,%s,%s::jsonb) ON CONFLICT(digest) DO NOTHING""",
            (expected_sha256, stamp(at), encoded(result)),
        )
        stored = db.execute(
            "SELECT summary FROM qe_events.diagnostics WHERE digest=%s",
            (expected_sha256,),
        ).fetchone()[0]
        require(stored == result, "conflicting receipt")
        return result


def latest(db):
    row = db.execute("""SELECT summary FROM qe_events.diagnostics WHERE as_of<=CURRENT_TIMESTAMP
                      ORDER BY as_of DESC,digest LIMIT 1""").fetchone()
    require(row, "no diagnostic")
    result = row[0]
    require(
        all(
            result[k] is False
            for k in (
                "execution_authorized",
                "cash_credit_permitted",
                "adjustment_permitted",
                "point_in_time",
            )
        ),
        "unexpected authority",
    )
    require(
        set(result)
        == {
            "as_of",
            "total",
            "review_sha256",
            "revision_sha256",
            "counts",
            "flags",
            "execution_authorized",
            "cash_credit_permitted",
            "point_in_time",
            "adjustment_permitted",
        },
        "invalid fields",
    )
    require(
        type(result["total"]) is int
        and result["total"] > 0
        and stamp(result["as_of"]) <= datetime.now(timezone.utc),
        "invalid report",
    )
    for field in ("review_sha256", "revision_sha256"):
        require(re.fullmatch("[0-9a-f]{64}", result[field]), "invalid digest")
    for field in ("counts", "flags"):
        values = result[field]
        require(
            isinstance(values, dict)
            and all(
                re.fullmatch("[A-Z_]{1,64}", key)
                and type(value) is int
                and 0 <= value <= result["total"]
                for key, value in values.items()
            ),
            "invalid counts",
        )
    require(sum(result["counts"].values()) == result["total"], "incomplete counts")
    return result
