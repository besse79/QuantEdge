"""Corporate action register for isolated QuantEdge PAPER experiments only."""

import json
import re
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from zoneinfo import ZoneInfo

CASH = {"ordinary_dividend", "special_dividend", "capital_return"}
IDENTITY = {"ticker", "isin", "venue"}
EXCHANGE = {"merger", "acquisition"}
SPLIT = {"split", "reverse_split", "stock_dividend"}
KINDS = CASH | IDENTITY | EXCHANGE | SPLIT | {"spinoff", "delisting"}
ZONES = {"USD": "America/New_York", "EUR": "Europe/Paris"}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def stamp(text):
    require(isinstance(text, str), "missing timestamp")
    t = datetime.fromisoformat(text)
    require(t.utcoffset() is not None, "missing zone")
    return t


def number(text):
    require(
        isinstance(text, str) and re.fullmatch(r"[0-9]{1,18}(?:\.[0-9]{1,16})?", text),
        "numeric string",
    )
    return Fraction(text)


def decimal(f):
    """Finite exact decimal text. Reject unpriced recurring reference prices."""
    n = f.denominator
    for p in (2, 5):
        while n % p == 0:
            n //= p
    require(n == 1, "non-decimal settlement")
    from decimal import localcontext

    with localcontext() as ctx:
        ctx.prec = max(60, len(str(f.numerator)) + f.denominator.bit_length())
        return format(Decimal(f.numerator) / Decimal(f.denominator), "f")


def candidate(row):
    """Import a cached evidence lead. No guesses about dividend subtype/publication."""
    doc = row.get("document", {})
    calendar = row["calendar"] if doc else row["source"]
    require(
        row.get("eligible") is False and row.get("key", "").count("/") == 1,
        "source row",
    )
    require(
        calendar["url"].startswith("https://stockanalysis.com/stocks/")
        and re.fullmatch("[a-f0-9]{64}", calendar["sha"]),
        "calendar provenance",
    )
    seen = max(map(stamp, [calendar["seen"], doc.get("observed_at", calendar["seen"])]))
    item = dict(
        instrument=row["key"].split("/")[0],
        event_id=row["key"],
        symbol=row["symbol"],
        kind="unclassified_dividend",
        status="CANDIDATE",
        revision=1,
        effective=row["ex"],
        ex=row["ex"],
        record=doc.get("record_day", row.get("record")),
        payment=doc.get("payment_day", row.get("payment")),
        amount=doc.get("amount", row.get("amount")),
        currency="USD",
        observed_at=seen.isoformat(),
        available_at=seen.isoformat(),
        published_at=None,
        announcement=doc.get("announcement_day"),
        calendar=calendar,
        accepted_at=doc.get("edgar_accepted_at"),
        accession=doc.get("accession"),
        source=doc.get("source", calendar["url"]),
        digest=doc.get("sha256", calendar["sha"]),
    )
    validate(item)
    require(
        number(item["amount"]) > 0 and item["ex"] <= item["record"] <= item["payment"],
        "dividend lead",
    )
    if doc:
        require(
            doc["kind"] == "dividend" and stamp(item["accepted_at"]) <= seen, "SEC lead"
        )
    return item


def validate(e):
    require(
        all(
            isinstance(e[k], str) and e[k].strip()
            for k in ("instrument", "source", "event_id")
        ),
        "identity",
    )
    require(
        e["source"].startswith("https://")
        and re.fullmatch("[a-f0-9]{64}", e["digest"]),
        "proof",
    )
    require(type(e["revision"]) is int and e["revision"] > 0, "version")
    require(e["status"] in ("CANDIDATE", "AMBIGUOUS", "VERIFIED", "WITHDRAWN"), "state")
    require(e["currency"] in ZONES, "currency")
    if e.get("zone"):
        ZoneInfo(e["zone"])
    effective = date.fromisoformat(e["effective"])
    for k in ("announcement", "ex", "record", "payment"):
        if e.get(k):
            date.fromisoformat(e[k])
    seen, available = stamp(e["observed_at"]), stamp(e["available_at"])
    require(available >= seen, "premature availability")
    if e.get("published_at"):
        require(
            stamp(e["published_at"]) <= available, "publication later than availability"
        )
    kind = e["kind"]
    require(
        kind in KINDS or kind in ("unclassified_dividend", "unclassified_action"),
        "type",
    )
    if e["status"] != "VERIFIED":
        return
    require(kind in KINDS, "subtype unknown")
    require(e.get("zone"), "exchange time zone required")
    require(
        all(
            e.get(k) is True
            for k in ["terms_checked", "identity_checked", "basis_checked"]
        ),
        "review",
    )
    require(
        e.get("basis") in ("raw", "split_normalized"), "unknown or total return basis"
    )
    require(
        not e.get("election_required") and not e.get("pending_dispute"), "complex terms"
    )
    amount = number(e.get("amount", "0"))
    numerator, denominator = e.get("numerator", 0), e.get("denominator", 1)
    require(
        type(numerator) is int
        and type(denominator) is int
        and numerator >= 0
        and denominator > 0,
        "ratio",
    )
    ratio = Fraction(numerator, denominator)
    if amount:
        if e.get("credited_at"):
            require(local_day(e, e["credited_at"]) >= e["payment"], "premature credit")
        require(
            e.get("payment") and date.fromisoformat(e["payment"]) >= effective,
            "payment",
        )
    if kind in CASH:
        require(
            amount and not ratio and not e.get("target") and e["basis"] == "raw",
            "cash basis",
        )
        require(
            e.get("ex") == e["effective"]
            and effective
            <= date.fromisoformat(e["record"])
            <= date.fromisoformat(e["payment"]),
            "entitlement",
        )
    if kind in SPLIT:
        require(
            not amount
            and not e.get("target")
            and ratio > 0
            and ((ratio < 1) if kind == "reverse_split" else (ratio > 1)),
            "split terms",
        )
    if kind in IDENTITY:
        require(ratio == 1 and not amount, "identity conversion")
    if kind == "delisting":
        require(
            not ratio
            and not e.get("target")
            and (amount or e.get("worthless_confirmed") is True),
            "settlement unknown",
        )
    if kind in EXCHANGE:
        require(
            (amount or ratio) and bool(ratio) == bool(e.get("target")), "exchange terms"
        )
    if kind == "spinoff":
        require(ratio > 0 and not amount, "spinoff terms")
    if kind in IDENTITY | {"spinoff"} or kind in EXCHANGE and ratio:
        require(
            e.get("target")
            and e["target"] != e["instrument"]
            and e.get("target_checked") is True
            and e.get("target_currency") == e["currency"],
            "successor identity",
        )
    if kind == "stock_dividend":
        require(
            e.get("ex") == e["effective"] and e.get("payment") == e["effective"],
            "deferred stock delivery",
        )


def encoded(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def init(db):
    with db.transaction():
        name = db.execute("SELECT current_database()").fetchone()[0]
        require(
            name == "quantedge_paper" or re.fullmatch("qe_v2_test_[0-9a-f]{32}", name),
            "dedicated QE database required",
        )
        lock(db)
        db.execute(Path(__file__).with_name("schema.sql").read_text())


def lock(db):
    db.execute("SELECT pg_advisory_xact_lock(426011, 203)")


def register(db, e, *, evidence=None):
    """Return whether a new immutable revision was stored."""
    validate(e)
    if e["status"] == "VERIFIED" or evidence is not None:
        require(
            isinstance(evidence, bytes)
            and evidence
            and sha256(evidence).hexdigest() == e["digest"],
            "digest mismatch",
        )
    key = e["event_id"]
    with db.transaction():
        lock(db)
        old = db.execute(
            "SELECT payload FROM qe_events.revisions WHERE event_id=%s ORDER BY revision DESC LIMIT 1",
            (key,),
        ).fetchone()
        if old:
            last = old[0]
            if encoded(last) == encoded(e):
                return False
            require(
                last["instrument"] == e["instrument"]
                and last["revision"] + 1 == e["revision"],
                "revision conflict",
            )
            require(
                stamp(last["available_at"]) < stamp(e["available_at"]),
                "non-monotone revision",
            )
        else:
            require(e["revision"] == 1, "revision gap")
        db.execute(
            "INSERT INTO qe_events.revisions VALUES (%s,%s,%s,%s,%s::jsonb)",
            (key, e["revision"], e["instrument"], stamp(e["available_at"]), encoded(e)),
        )
        return True


def visible(db, at):
    return [
        r[0]
        for r in db.execute(
            """SELECT DISTINCT ON (event_id) payload FROM qe_events.revisions
              WHERE available_at<=%s ORDER BY event_id,revision DESC""",
            (stamp(at),),
        )
    ]


def local_day(e, at):
    return (
        stamp(at)
        .astimezone(ZoneInfo(e.get("zone", ZONES[e["currency"]])))
        .date()
        .isoformat()
    )


def _factor(price, e):
    """Exact rational price. Already normalized split histories stay untouched."""
    validate(e)
    require(
        e["status"] == "VERIFIED" and e["kind"] in SPLIT,
        "no standalone split adjustment",
    )
    return number(price) * (
        Fraction(e.get("denominator", 1), e["numerator"]) if e["basis"] == "raw" else 1
    )


def adjusted_reference(raw_price, day, instrument, events, at, historical=False):
    """Rebuild each quote from its original immutable value and versioned inputs."""
    value = number(raw_price)
    require(value > 0, "nonpositive price")
    seen = {}
    days = set()
    for e in events:
        if e["instrument"] != instrument:
            continue
        validate(e)
        if e["effective"] <= day or e["effective"] > local_day(e, at):
            continue
        require(stamp(e["available_at"]) <= stamp(at), "adjustment not available")
        require(not historical or e.get("published_at"), "PIT needs publication")
        key = e["event_id"]
        if key in seen:
            require(seen[key] == encoded(e), "multiple economic revisions")
            continue
        require(e["effective"] not in days, "unresolved same-day events")
        value *= _factor("1", e)
        seen[key] = encoded(e)
        days.add(e["effective"])
    return value


def open_book(db, shares):
    for k, q in shares.items():
        require(
            k and number(q) > 0 and (number(q) * 10**6).denominator == 1,
            "invalid holding",
        )
    db.execute(
        "INSERT INTO qe_events.book VALUES (1,%s::jsonb)",
        (encoded(dict(shares=shares, cash={}, rights={}, last=None, retired=[])),),
    )


def read(db):
    return db.execute("SELECT payload FROM qe_events.book WHERE id=1").fetchone()[0]


def apply(state, e):
    key, src, kind = e["event_id"], e["instrument"], e["kind"]
    shares = state["shares"]
    held = number(shares.get(src, "0"))
    amount = number(e.get("amount", "0"))
    require(src not in state["retired"], "retired instrument")
    if held and amount:
        state["rights"][key] = dict(
            due=e["payment"],
            credited_at=e.get("credited_at"),
            currency=e["currency"],
            value=decimal(held * amount),
            zone=e.get("zone", ZONES[e["currency"]]),
        )
    if kind not in CASH:
        if kind != "spinoff":
            shares.pop(src, None)
        if kind not in SPLIT | {"spinoff"}:
            state["retired"].append(src)
        if held and e.get("numerator"):
            dst = e.get("target") or src
            require(dst not in state["retired"], "retired target")
            units = held * Fraction(e["numerator"], e.get("denominator", 1))
            require((units * 10**6).denominator == 1, "cash in lieu unresolved")
            shares[dst] = decimal(number(shares.get(dst, "0")) + units)


def advance(db, at, *, historical=False):
    """Run before trading. Delayed evidence or revised booked events require review."""
    with db.transaction():
        lock(db)
        state = read(db)
        require(
            not state["last"] or stamp(at) >= stamp(state["last"]),
            "retroactive processing",
        )
        processed = {
            k: (r, d)
            for k, r, d in db.execute(
                "SELECT event_id,revision,effective FROM qe_events.postings"
            )
        }
        events = visible(db, at)
        for e in events:
            key = e["event_id"]
            if key in processed:
                require(
                    processed[key][0] == e["revision"],
                    "booked revision must be reconciled",
                )
                continue
            today = local_day(e, at)
            if e["effective"] > today:
                continue
            touched = {e["instrument"], e.get("target")}
            exposure = set(state["shares"]) | set(state["retired"])
            if not (touched & exposure):
                continue
            require(e["status"] == "VERIFIED", "unqualified event")
            require(not historical or e.get("published_at"), "PIT needs publication")
            require(e["effective"] == today, "late action needs opening state")
            validate(e)
            # Multiple events touching one security on the same day require explicit sequencing.
            dst = e.get("target") or e["instrument"]
            common = db.execute(
                """SELECT 1 FROM qe_events.postings WHERE effective=%s
                                 AND (instrument IN (%s,%s) OR target IN (%s,%s))""",
                (today, e["instrument"], dst, e["instrument"], dst),
            ).fetchone()
            require(not common, "same-day conflict")
            apply(state, e)
            db.execute(
                "INSERT INTO qe_events.postings VALUES (%s,%s,%s,%s,%s,%s)",
                (key, e["revision"], today, e["instrument"], dst, stamp(at)),
            )
        for key, claim in list(state["rights"].items()):
            # A date alone gives no proof of intraday credit time. Defer to next local day.
            if (
                stamp(claim["credited_at"]) <= stamp(at)
                if claim.get("credited_at")
                else claim["due"] < local_day(claim, at)
            ):
                c = claim["currency"]
                value = number(state["cash"].get(c, "0")) + number(claim["value"])
                state["cash"][c] = decimal(value)
                db.execute(
                    "INSERT INTO qe_events.payments VALUES (%s,%s,%s,%s)",
                    (key, c, claim["value"], stamp(at)),
                )
                del state["rights"][key]
        state["last"] = at
        db.execute(
            "UPDATE qe_events.book SET payload=%s::jsonb WHERE id=1", (encoded(state),)
        )
        return state


def coverage(events, instrument, start, end, at, *, certificate=None, historical=False):
    """Assess one window from visible(db, at). No implicit proof of event absence.

    Certificate is an upstream completeness attestation for this exact set of
    economic IDs, revisions and digests, including an explicit empty manifest.
    The caller must authenticate its issuer; this function grants no permission.
    """
    lo, hi = date.fromisoformat(start), date.fromisoformat(end)
    require(lo <= hi, "reversed interval")
    cutoff = stamp(at)
    reasons = set()
    ids = set()
    terms = []
    days = set()
    for e in events:
        if e["instrument"] != instrument and e.get("target") != instrument:
            continue
        validate(e)
        if stamp(e["available_at"]) > cutoff:
            reasons.add("NOT_AVAILABLE")
            continue
        if not lo <= date.fromisoformat(e["effective"]) <= hi:
            continue
        if e["event_id"] in ids:
            reasons.add("AMBIGUOUS_REVISION")
        if e["effective"] in days:
            reasons.add("SAME_SESSION_SEQUENCE_UNRESOLVED")
        days.add(e["effective"])
        ids.add(e["event_id"])
        terms.append(
            (e["event_id"], e["revision"], sha256(encoded(e).encode()).hexdigest())
        )
        if e["status"] != "VERIFIED":
            reasons.add("EVENT_" + e["status"])
        if historical and not e.get("published_at"):
            reasons.add("PUBLICATION_UNKNOWN")
    digest = sha256(encoded(sorted(terms)).encode()).hexdigest()
    if not certificate:
        reasons.add("EVENT_COVERAGE_UNPROVEN")
    else:
        c = certificate
        if (
            c.get("instrument") != instrument
            or c.get("start") != start
            or c.get("end") != end
            or c.get("verified") is not True
            or c.get("manifest_sha256") != digest
            or not isinstance(c.get("source"), str) or not c["source"].strip()
            or not c.get("identity_verified") is True
            or not c.get("basis_verified") is True
        ):
            reasons.add("COVERAGE_MISMATCH")
        if stamp(c["available_at"]) > cutoff or stamp(c["observed_at"]) > stamp(
            c["available_at"]
        ):
            reasons.add("COVERAGE_NOT_AVAILABLE")
        if historical and not c.get("published_at"):
            reasons.add("COVERAGE_PUBLICATION_UNKNOWN")
        if c.get("published_at") and stamp(c["published_at"]) > stamp(
            c["observed_at"]
        ):
            reasons.add("COVERAGE_PUBLICATION_LATE")
        if hi > cutoff.astimezone(ZoneInfo(c["zone"])).date():
            reasons.add("FUTURE_WINDOW")
    return dict(
        instrument=instrument,
        count=len(terms),
        manifest_sha256=digest,
        complete=not reasons,
        reasons=sorted(reasons),
        authorized=False,
    )
