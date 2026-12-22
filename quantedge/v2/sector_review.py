"""Append dated sector observations only to a fully blocked diagnostic."""
from copy import deepcopy
from datetime import datetime, timezone, timedelta
from hashlib import sha256
import json
import re

from .admission import clock, evaluate


def supplement(raw, reference, observations, *, at):
    gate = json.loads(raw)
    report = gate["v2"]
    cutoff = clock(gate["checked_at"])
    if (gate["authorized"] is not False or gate["manifest_verified"] is not False
            or report["execution_authorized"] is not False or report["individual"] != 0
            or report["checked_at"] != gate["checked_at"] or cutoff >= at
            or at > datetime.now(timezone.utc)
            or gate["reference_sha256"] != sha256(reference).hexdigest()
            or report["source"] != gate["reference_sha256"]):
        raise ValueError("unverified diagnostic")
    doc = json.loads(reference)
    if doc["as_of"] != report["as_of"] or doc["membership_verified"] is not False:
        raise ValueError("reference mismatch")
    linked = [m for m in doc["markets"]["EURONEXT"] if m.get("mkd_candidate")]
    members = {m["mkd_candidate"]: m for m in linked}
    if len(members) != len(linked):
        raise ValueError("ambiguous listing")
    rows = deepcopy(report["rows"])
    proofs = {}
    for row in rows:
        if not row["data"] or row["signal"] != "SIGNAL_INELIGIBLE" or row["upper"] is not None:
            raise ValueError("expected blocked instrument")
        uid = row["id"]
        if row["sector"] or uid not in observations:
            continue
        member, obs = members[uid], observations[uid]
        seen = clock(obs["observed_at"])
        if (not at - timedelta(days=14) <= seen <= at or row["currency"] != "EUR"
                or obs["taxonomy"] not in ("Euronext", "Onvista")
                or not obs["industry"].strip() or not re.fullmatch("[a-f0-9]{64}", obs["sha256"])
                or member["isin"] != obs["isin"]
                or any(not row[k] == member[k] == obs[k] for k in ("symbol", "mic", "currency"))):
            raise ValueError("sector evidence")
        row.update(sector=obs["taxonomy"] + "/" + obs["industry"], sector_seen=obs["observed_at"])
        proofs[uid] = obs
    if not proofs:
        raise ValueError("no new observations")
    result = evaluate([r["id"] for r in rows], rows, manifest=False, benchmarks={})
    if (result["individual"] or result["research"] != report["research"]
            or set(report["global_blocks"]) - set(result["global_blocks"]) - {"SECTOR_UNKNOWN"}):
        raise ValueError("unrelated change")
    gate["sector_supplement"] = dict(observations=proofs, prior_sha256=sha256(raw).hexdigest(),
                                     prior_checked_at=gate["checked_at"], authorized=False)
    gate["checked_at"] = at.isoformat()
    report.update(result, checked_at=at.isoformat(), gate_checked_at=at.isoformat())
    return gate
