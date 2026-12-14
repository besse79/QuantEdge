"""Read-only action history bound to an immutable review and dated ticker evidence."""

from datetime import date
from hashlib import sha256
import json
import re
from urllib.parse import urlsplit
from uuid import UUID

from .evidence import inspect, latest
from .registry import encoded, number, require, stamp, visible
from .replay import unique
from .terms import transformation


def read(folder, digest):
    require(re.fullmatch(r"[a-f0-9]{64}", digest), "checksum")
    with (folder / digest).open("rb") as stream:
        raw = stream.read(8 * 1024 * 1024)
    require(len(raw) < 8 * 1024 * 1024 and sha256(raw).hexdigest() == digest, "body")
    return json.loads(raw, object_pairs_hook=unique)


def lineage(record, cutoff):
    """Check a reviewed ticker transition. Never infer continuity from a name match."""
    UUID(record["instrument"])
    before, after = record["previous"], record["current"]
    effect = date.fromisoformat(record["transition"])
    issuer = record["issuer"]
    require(type(issuer) is int and issuer > 0 and before != after, "issuer")
    require(record["mic"] == "XNYS" and record["currency"] == "USD"
            and record["authorized"] is False
            and record["issuer_publication_instant"] is None, "authority")
    docs = record["documents"]
    require(set(docs) == {"bank_announcement", "supplement", "prospectus",
                          "blackrock_announcement", "blackrock_completion"}, "evidence")
    times = []
    hashes = set()
    for doc in [*docs.values(), *record["sec_witnesses"]]:
        source = urlsplit(doc["source"])
        digest = doc["sha256"]
        require(source.scheme == "https" and source.netloc in {
            "www.bny.com", "www.sec.gov", "www.blackrock.com"
        } and re.fullmatch("[a-f0-9]{64}", digest) and digest not in hashes, "document")
        hashes.add(digest)
        times.append(stamp(doc["observed_at"]))
    require(max(times) == stamp(record["available_at"]) <= stamp(cutoff), "availability")
    observed = set()
    accessions = set()
    for w in record["sec_witnesses"]:
        accession = w["accession"]
        filed = date.fromisoformat(w["filing_day"])
        prefix = f"https://www.sec.gov/Archives/edgar/data/{issuer}/{accession.replace('-', '')}/"
        accepted = stamp(w["edgar_accepted_at"])
        require(re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", accession)
                and accession not in accessions and w["source"].startswith(prefix)
                and accepted <= stamp(w["observed_at"])
                and filed <= stamp(w["observed_at"]).date(), "filing")
        require(w["ticker"] == (before if filed < effect else after), "ticker")
        accessions.add(accession)
        observed.add(w["ticker"])
    require(observed == {before, after}, "unbracketed transition")
    foreign = record["other_instrument"]
    last = date.fromisoformat(foreign["last_trading_day"])
    require(foreign["symbol"] == after and last < effect
            and number(foreign["amount_usd"]) > 0 and foreign["ex_to_pay"], "other listing")
    for ex, paid in foreign["ex_to_pay"].items():
        require(date.fromisoformat(ex) <= last and date.fromisoformat(ex) <= date.fromisoformat(paid),
                "other distribution")
    return dict(issuer=issuer, previous=before, current=after, transition=str(effect),
                mic=record["mic"], currency=record["currency"], evidence_at=record["available_at"],
                filings=len(accessions), merge_permitted=False)


def classify(record, event):
    require(event["instrument"] == record["instrument"]
            and event["currency"] == record["currency"], "listing")
    effective = date.fromisoformat(event["effective"])
    old = effective < date.fromisoformat(record["transition"])
    expected = record["previous"] if old else record["current"]
    foreign = record["other_instrument"]
    if event["symbol"] == expected:
        return "SYMBOL_CONSISTENT"
    if (old and event["symbol"] == foreign["symbol"]
            and event.get("ex") == event["effective"] and event["ex"] in foreign["ex_to_pay"]
            and number(event["amount"]) == number(foreign["amount_usd"])):
        return "FOREIGN_IDENTITY"
    return "IDENTITY_UNRESOLVED"


def history(db, folder, instrument):
    receipt = latest(db)
    at = receipt["as_of"]
    rows = read(folder, receipt["review_sha256"])
    by_id = {r["event_id"]: r for r in rows}
    events = visible(db, at)
    versions = sorted([e["event_id"], e["revision"], e["digest"]] for e in events)
    require(len(events) == len(rows) == len(by_id) == receipt["total"]
            and sha256(encoded(versions).encode()).hexdigest() == receipt["revision_sha256"]
            and set(by_id) == {e["event_id"] for e in events}, "revision")
    index = read(folder, (folder / "lineage.sha256").read_text("ascii").strip())
    record = index.get(instrument)
    identity = lineage(record, at) if record is not None else None
    if record is not None:
        require(record["instrument"] == instrument, "identity index")
    result = []
    for event in events:
        if event["instrument"] != instrument:
            continue
        row = by_id[event["event_id"]]
        check = inspect(event, row, at)
        status = classify(record, event) if identity else "NOT_REVIEWED"
        require(("FOREIGN_IDENTITY" in check["flags"]) == (status == "FOREIGN_IDENTITY"),
                "unconfirmed foreign identity")
        result.append(dict(
            **{k: event.get(k) for k in ("symbol", "revision", "kind", "currency",
               "announcement", "published_at", "available_at", "effective", "record", "payment")},
            transformation=(transformation(row["verdict"])
                            if check["resolution"] == "RATIO" else None),
            identity=status, evidence_at=row["verdict"]["evidence_at"],
            issuer_excerpt_count=row["verdict"].get("issuer_excerpt_count"), **check,
        ))
    return dict(instrument=instrument, as_of=at, review_sha256=receipt["review_sha256"],
                lineage=identity, events=sorted(result, key=lambda e: e["effective"]),
                coverage_certified=False, cash_credit_permitted=False,
                adjustment_permitted=False, execution_authorized=False)
