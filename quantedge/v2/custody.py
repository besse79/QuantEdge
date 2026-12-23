"""Research-only intake of externally authenticated, exact-window approvals."""
from hashlib import sha256
import json
from datetime import timedelta

from quantedge.calendar import exchange_sessions
from .admission import Proof, clock
from .actions import prepare
from .guards import qualify


def fingerprint(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                             allow_nan=False).encode()).hexdigest()


def request(row, reference):
    """Nothing in the request itself can attest to its correctness."""
    if row["execution_authorized"] is not False or row["upper"] is not None:
        raise ValueError("unexpected review status")
    evidence = {k: row[k] for k in ("id", "symbol", "mic", "currency", "start", "as_of",
                                    "receipt", "seen", "daily_digest", "daily_seen",
                                    "daily_status", "event_candidates", "present",
                                    "missing_after_listing", "warmup", "data", "bars_sha256", "zero_volume_days")}
    evidence["reference"] = reference
    state = ("WAIT_HISTORY" if row["warmup"] else
             "REPAIR_PRICE" if row["present"] != 253 or row["missing_after_listing"]
             or "MISSING_OR_DUPLICATE" in row["data"] else
             "REVIEW_ACTIVITY" if row["zero_volume_days"] else "NEEDS_INDEPENDENT_REVIEW")
    return dict(key=fingerprint(evidence), evidence=evidence, state=state,
                execution_authorized=False)


def assess_window(item, bars, events, documents, decision, *, lookup):
    """lookup must be supplied by an independent custodian, never the producer.

    A positive result is a research finding. It cannot authorize execution.
    """
    e = item["evidence"]
    if item["key"] != fingerprint(e) or item["execution_authorized"] is not False:
        raise ValueError("changed intake")
    if item["state"] != "NEEDS_INDEPENDENT_REVIEW" or e["zero_volume_days"] or e["warmup"] or e["missing_after_listing"] or "MISSING_OR_DUPLICATE" in e["data"]:
        raise ValueError("incomplete intake")
    now = clock(decision)
    grant = lookup(item["key"])
    if grant is None:
        return dict(qualified=False, reasons=["NO_INDEPENDENT_RECEIPT"], execution_authorized=False)
    if (grant["producer"].strip().casefold() == grant["reviewer"].strip().casefold()
            or not grant["producer"].strip() or not grant["reviewer"].strip()
            or grant["revoked"] is not False or grant["approved"] is not True
            or grant["key"] != item["key"] or grant["bars_sha256"] != e["bars_sha256"]
            or e["bars_sha256"] != fingerprint(bars)
            or not clock(grant["approved_at"]) <= now < clock(grant["expires_at"])):
        raise ValueError("invalid review grant")
    certificate = grant["certificate"]
    if (any(clock(bar["seen"]) > clock(grant["approved_at"]) for bar in bars)
            or clock(certificate["available_at"]) > clock(grant["approved_at"])
            or e["present"] != 253 or len(bars) != 253 or bars[0]["day"] != e["start"]
            or bars[-1]["day"] != e["as_of"]):
        raise ValueError("window mismatch")
    sources = {e["receipt"]: e["seen"]}
    if e["daily_status"] == "FULL_DAILY_BAR":
        sources[e["daily_digest"]] = e["daily_seen"]
    provider=e.get("source","yahoo")
    if provider=="euronext":
        from .prospective import valid_isin
        if (not valid_isin(e["isin"]) or e["currency"]!="EUR"
                or e["mic"] not in ("XAMS","XPAR","XBRU","XLIS")
                or e["daily_digest"] is not None or certificate["basis"]!="raw"
                or certificate["source"]!="euronext" or certificate["isin"]!=e["isin"]
                or certificate["conflicts_reviewed"] is not True):
            raise ValueError("exchange review")
    elif provider!="yahoo":
        raise ValueError("unknown provider")
    for bar in bars:
        if bar["volume"] <= 0:
            raise ValueError("unresolved activity")
        if bar.get("provider") != provider or sources.get(bar["digest"]) != bar["seen"] or bar["symbol"] != e["symbol"]:
            raise ValueError("bar provenance")
    member = {k: e[k] for k in ("id", "symbol", "mic", "currency")}
    result, adjusted, _ = prepare(bars, member, events, decision,
                                  certificate=certificate, documents=documents)
    if not result["complete"]:
        return dict(qualified=False, reasons=result["reasons"], execution_authorized=False)
    sessions = exchange_sessions(e["mic"], now.date()-timedelta(days=550), now.date()+timedelta(days=7))
    proof = Proof(identity=True, calendar=True, events=True, basis=True, provenance=True)
    verdict = qualify(member, sessions, adjusted, decision, proof)
    return dict(qualified=not verdict["data"], reasons=verdict["data"], execution_authorized=False)
