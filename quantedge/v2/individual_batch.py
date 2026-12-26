"""Research only. Operator and source pins must come from outside the intake."""
from hashlib import sha256

from .admission import clock
from .custody import assess_window, request
from .receipt_pipeline import read
from .signed_review import verified_lookup


def refused(reason):
    return dict(qualified=False, execution_authorized=False, reasons=[reason])


def review(raw, digest, decision, *, operator=None, manifest=None, packets=None):
    """Review Yahoo forward receipts. Never infer admission from the cohort.

    operator.independent_sources maps approved document digests to
    (canonical upstream family, source). Pins are maintained out of band.
    """
    if sha256(raw).hexdigest() != digest:
        raise ValueError("changed forward archive")
    doc = read(raw)
    if (doc["execution_authorized"] is not False or doc["errors"] or doc["partial"]
            or clock(doc["checked_at"]) > clock(decision)):
        raise ValueError("ineligible archive")
    rows = doc["analysis"]["rows"]
    if (not rows or len(rows) != len(doc["receipts"])
            or {r["id"] for r in rows} != set(doc["receipts"])):
        raise ValueError("roster mismatch")
    lookup = None
    if manifest is not None:
        if not operator:
            raise ValueError("missing external operator")
        lookup = verified_lookup(*manifest, decision, operator=operator)
    results = []
    for row in rows:
        meta = doc["receipts"][row["id"]]
        if (meta["chart"], meta["received"], meta["session"]) != (
                row["receipt"], row["seen"], row["as_of"]):
            raise ValueError("receipt mismatch")
        item = request(row, digest)
        key = item["key"]
        if item["state"] != "NEEDS_INDEPENDENT_REVIEW":
            result = refused(item["state"])
        elif lookup is None or lookup(key) is None:
            result = refused("NO_INDEPENDENT_RECEIPT")
        elif key not in (packets or {}):
            result = refused("MISSING_PACKET")
        else:
            try:
                result = inspect(item, packets[key], operator, lookup, decision)
            except (KeyError, ValueError, TypeError, ArithmeticError, IndexError,
                    AttributeError, OverflowError) as exc:
                result = refused("INVALID_PACKET:" + type(exc).__name__)
        results.append(dict(item, **result))
    return dict(archive=digest, decision=decision, rows=results,
                qualified=sum(r["qualified"] for r in results), execution_authorized=False)


def inspect(item, packet, operator, lookup, decision):
    cert = lookup(item["key"])["certificate"]
    proof = sha256(packet["independent_document"]).hexdigest()
    pin = operator["independent_sources"].get(proof)
    if not pin or cert.get("independent_sha256") != proof:
        return refused("UNAPPROVED_DOCUMENT")
    family, source = pin
    e = item["evidence"]
    if (family not in ("issuer", "exchange", "regulator") or source != cert["source"]
            or proof in (e["receipt"], e["daily_digest"])):
        return refused("NON_INDEPENDENT_SOURCE")
    return assess_window(item, packet["bars"], packet["events"], packet["documents"],
                         decision, lookup=lookup)
