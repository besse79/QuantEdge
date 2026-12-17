"""Reconcile dated research leads. Never sign, grant coverage or authorize orders."""
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
import gzip
import json
from uuid import UUID
from zoneinfo import ZoneInfo

from .admission import evaluate
from .registry import candidate, require, stamp
from .replay import unique


def read(raw):
    return json.loads(raw, object_pairs_hook=unique)


def roster(snapshot, cutoff):
    require(snapshot["membership_verified"] is False and snapshot["observed_only"] is True,
            "only observation manifests")
    require(stamp(snapshot["assembled_at"]) <= cutoff, "future manifest")
    matched, missing = {}, []
    for market, field, currency in (("SP500", "cik", "USD"), ("EURONEXT", "isin", "EUR")):
        for x in snapshot["markets"][market]:
            uid = x.get("mkd_candidate")
            identity = (x["symbol"], x["mic"], x["currency"], x.get(field))
            require(x["currency"] == currency, "currency")
            if not uid:
                missing.append(identity)
                continue
            require(str(UUID(uid)) == uid and uid not in matched and identity[3], "listing")
            require(stamp(x["mkd_valid_from"]) <= cutoff, "future listing")
            matched[uid] = identity
    return matched, missing


def compare(event, leads):
    """Economic agreement is weaker than independent publication or completeness."""
    if event["kind"] != "dividends":
        return "TRANSFORMATION_REVIEW"
    if not leads:
        return "SINGLE_SOURCE"
    for item in leads:
        if (item["ex"] != event["effective_date"]
                or Decimal(item["amount"]) != Decimal(str(event["values"]["amount"]))):
            return "CONFLICT"
    if len({(i["record"], i["payment"]) for i in leads}) != 1:
        return "CONFLICT"
    return "SEC_AND_CALENDAR" if any(i.get("accession") for i in leads) else "CALENDAR_MATCH"


def inspect_events(root, row, cutoff, day, leads):
    uid = row["id"]
    meta = read((root / (uid + ".json")).read_bytes())
    raw = gzip.decompress((root / (uid + ".json.gz")).read_bytes())
    require(sha256(raw).hexdigest() == meta["sha256"] and meta["instrument_id"] == uid
            and all(row[k] == meta[k] for k in ("symbol", "currency", "mic"))
            and meta["provider"] == "yahoo" and meta["paper_eligible"] is False
            and meta["complete"] is False and stamp(meta["observed_at"]) <= cutoff,
            "event provenance")
    chart, = read(raw)["chart"]["result"]
    require(chart["meta"]["symbol"] == row["symbol"]
            and chart["meta"]["currency"] == row["currency"], "provider identity")
    tz = ZoneInfo(chart["meta"]["exchangeTimezoneName"])
    source = {(kind, key): value for kind, group in chart.get("events", {}).items()
              for key, value in group.items()}
    review = []
    for event in meta["events"]:
        kind, key = event["kind"], str(event["provider_key"])
        value = source.pop((kind, key))
        effective = datetime.fromtimestamp(value["date"], tz).date()
        require(value == event["values"] and str(effective) == event["effective_date"],
                "source mismatch")
        if effective > day or (day - effective).days > 550:
            continue
        hits = leads.get(uid + "/" + key, []) if kind == "dividends" else []
        require(all(i["currency"] == row["currency"] and i["symbol"] == row["symbol"]
                    for i in hits), "cross listing")
        review.append(dict(day=str(effective), kind=kind, key=key, result=compare(event, hits),
                           lead_digests=sorted({i["digest"] for i in hits})))
    require(not source, "omitted events")
    return meta["sha256"], review


def build(receipt, manifest, previous, root, inputs):
    gate = read(receipt)
    report = gate["v2"]
    day = date.fromisoformat(gate["reference"])
    cutoff = stamp(gate["checked_at"])
    current = read(manifest)
    prior = read(previous)
    require(gate["authorized"] is False and gate["manifest_verified"] is False
            and report["execution_authorized"] is False
            and gate["reference_sha256"] == report["source"] == sha256(manifest).hexdigest()
            and report["as_of"] == current["as_of"] == str(day)
            and gate["checked_at"] == report["checked_at"] == report["gate_checked_at"]
            and date.fromisoformat(prior["as_of"]) < day < cutoff.date()
            and stamp(prior["assembled_at"]) < stamp(current["assembled_at"]), "receipt binding")
    ids, missing = roster(current, cutoff)
    old, _ = roster(prior, cutoff)
    rows = report["rows"]
    reject = [k for k, v in ids.items() if v[0] in gate["excluded"]]
    require(len(reject) == len(set(gate["excluded"])) == len(gate["excluded"])
            and len(ids) == gate["identified"]
            and all(x["signal"] == "SIGNAL_INELIGIBLE" and x["data"] and x["upper"] is None
                    for x in rows), "unexpected partition")
    checked = evaluate(sorted(set(ids) - set(reject)), rows, manifest=False, benchmarks={})
    for key in ("global_blocks", "coverage", "ranks", "individual", "research", "state"):
        require(checked[key] == report[key], "gate drift " + key)
    leads = defaultdict(list)
    for payload in inputs:
        for entry in read(payload):
            item = candidate(entry)
            if stamp(item["available_at"]) <= cutoff:
                leads[item["event_id"]].append(item)
    counts, results = Counter(), []
    for row in rows:
        uid = row["id"]
        require(ids[uid][:3] == (row["symbol"], row["mic"], row["currency"]), "identity")
        identity = ("NEW" if uid not in old else
                    "UNCHANGED" if ids[uid] == old[uid] else "CHANGED")
        digest, events = inspect_events(root, row, cutoff, day, leads)
        counts.update(e["result"] for e in events)
        results.append(dict(id=uid, listing=ids[uid], identity=identity, provider_hash=digest,
                            evidence=events, missing=sorted(row["data"]), eligible=False))
    return dict(as_of=str(day), checked_at=gate["checked_at"], report_sha256=sha256(receipt).hexdigest(),
                previous_sha256=sha256(previous).hexdigest(), reference_sha256=report["source"],
                input_sha256=[sha256(i).hexdigest() for i in inputs], unmatched=missing,
                excluded=gate["excluded"], groups=checked["coverage"], ranks=checked["ranks"],
                blocks=checked["global_blocks"], events=dict(counts), rows=results,
                no_events_unproven=sum(not x["evidence"] for x in results),
                execution_authorized=False, certified=False, eligible=False)
