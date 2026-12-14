"""Combine independently authenticated evidence and immutable OHLCV in the research adapter."""

from hashlib import sha256

from . import registry
from .admission import clock, validate


def prepare(
    bars, member, events, at, *, certificate=None, documents=None, historical=False
):
    """No posting. Caller supplies trusted completeness records separately from candidates."""
    docs = documents or {}
    instrument = member["id"]
    dates = [b["day"] for b in bars]
    if not dates or sorted(set(dates)) != dates:
        raise ValueError("calendar")
    start, end = dates[0], dates[-1]
    result = registry.coverage(
        events,
        instrument,
        start,
        end,
        at,
        certificate=certificate,
        historical=historical,
    )
    errors = set(result["reasons"])
    if certificate:
        if (
            certificate.get("mic") != member["mic"]
            or certificate.get("currency") != member["currency"]
        ):
            errors.add("VENUE_OR_CURRENCY")
        if certificate.get("basis") not in ("raw", "split_normalized"):
            errors.add("PRICE_BASIS")
        if sorted({x["digest"] for x in bars}) != certificate.get("bar_sources"):
            errors.add("SERIES_REVISION")
        if clock(certificate["observed_at"]) < max(clock(x["seen"]) for x in bars):
            errors.add("SERIES_NOT_YET_OBSERVED")
    ratios = []
    rights = []
    for e in events:
        if (
            instrument not in (e["instrument"], e.get("target"))
            or not start <= e["effective"] <= end
        ):
            continue
        if e["status"] != "VERIFIED" or clock(e["available_at"]) > clock(at):
            continue
        if (
            e["digest"] not in docs
            or sha256(docs[e["digest"]]).hexdigest() != e["digest"]
        ):
            errors.add("DOCUMENT_MISMATCH")
        if e["effective"] not in dates:
            errors.add("OFF_SESSION")
        if e["currency"] != member["currency"]:
            errors.add("ACTION_CURRENCY")
        if e["kind"] in registry.SPLIT:
            if not certificate or e["basis"] != certificate.get("basis"):
                errors.add("SPLIT_BASIS_MISMATCH")
            ratios.append(e)
        elif e["kind"] in registry.CASH:
            rights.append(e)
        else:
            errors.add("COMPLEX_LINEAGE_REQUIRES_RECONCILIATION")
    if errors:
        return dict(result, complete=False, reasons=sorted(errors)), [], []
    output = []
    for b in bars:
        validate(b)
        if any(b[f] != member[f] for f in ("id", "mic", "currency")):
            raise ValueError("quote identity")
        if clock(b["seen"]) > clock(at):
            raise ValueError("future receipt")
        if b.get("applied_manifest") is not None:
            raise ValueError("derived input")
        new = dict(b, applied_manifest=result["manifest_sha256"])
        for field in ("open", "high", "low", "close"):
            value = registry.adjusted_reference(
                str(b[field]), b["day"], instrument, ratios, at, historical
            )
            new[field] = registry.decimal(value)
        validate(new)
        output.append(new)
    # Price momentum ignores cash distributions. Actual entitlement needs dated inventory.
    return result, output, rights
