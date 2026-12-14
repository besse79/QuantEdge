"""Recompute the non-authorizing view from a digest-pinned dated partition."""

import hashlib
import json
import re
from collections import Counter
from datetime import date, datetime, timezone
from math import isfinite
from pathlib import Path
from uuid import UUID

from .admission import clock, evaluate


def review(folder: Path, *, historical=False, details=False):
    """Use only the server-side report selected at deployment. No client proof inputs."""
    digest = (folder / "current.sha256").read_text("ascii").strip()
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("digest")
    with (folder / (digest + ".json")).open("rb") as stream:
        raw = stream.read(8 * 1024 * 1024)
    if len(raw) >= 8 * 1024 * 1024 or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("archive")
    source = json.loads(raw)
    # The optional scheduled observation is independent of the pinned fallback.
    # An existing but inconsistent observation must never be silently skipped.
    origin = "archive"
    try:
        stream = (folder / "scheduled.json").open("rb")
    except FileNotFoundError:
        pass
    else:
        with stream:
            observed = stream.read(8 * 1024 * 1024)
        if len(observed) >= 8 * 1024 * 1024:
            raise ValueError("scheduled size")
        gate = json.loads(observed)
        candidate = gate["v2"]
        markets = gate["markets"]
        counts = Counter(row["mic"] + " " + row["currency"] for row in candidate["rows"])
        if (
            gate["authorized"] is not False
            or gate["manifest_verified"] is not False
            or gate["reference"] != candidate["as_of"]
            or gate["reference_sha256"] != candidate["source"]
            or gate["checked_at"] != candidate["gate_checked_at"]
            or gate["checked_at"] != candidate["checked_at"]
            or clock(gate["checked_at"]) <= clock(source["checked_at"])
            or candidate["as_of"] < source["as_of"]
            or gate["identified"] != len(candidate["rows"]) + len(gate["excluded"])
            or counts != {k: v["expected"] for k, v in markets.items()}
        ):
            raise ValueError("scheduled partition")
        source = candidate
        digest = hashlib.sha256(observed).hexdigest()
        origin = "scheduled"
    at = clock(source["checked_at"])
    if not (
        date.fromisoformat(source["as_of"]) <= at.date()
        and clock(source["gate_checked_at"]) <= at <= datetime.now(timezone.utc)
    ):
        raise ValueError("cutoff")
    if (
        source["execution_authorized"] is not False
        or source["state"] != "UNIVERSE_INSUFFICIENT"
        or not re.fullmatch("[a-f0-9]{64}", source["source"])
    ):
        raise ValueError("report")
    rows = source["rows"]
    for row in rows:
        if (
            str(UUID(row["id"])) != row["id"]
            or row["currency"] not in ("EUR", "USD")
            or not re.fullmatch("[A-Z0-9]{4}", row["mic"])
        ):
            raise ValueError("identity")
        if (
            not row["data"]
            or row["signal"] != "SIGNAL_INELIGIBLE"
            or row["upper"] is not None
        ):
            raise ValueError("expected blocked evidence")
        if row["score"] is not None and not isfinite(row["score"]):
            raise ValueError("score")
    result = evaluate(
        [r["id"] for r in rows],
        rows,
        manifest=False,
        benchmarks={},
        historical=historical,
    )
    if (
        result["coverage"] != source["coverage"]
        or result["research"] != source["research"]
        or source["individual"] != 0
    ):
        raise ValueError("partition")
    output = dict(
        version=2,
        origin=origin,
        mode="historical" if historical else "prospective",
        dated_snapshot=True,
        as_of=source["as_of"],
        checked_at=source["checked_at"],
        reference_sha256=source["source"],
        report_sha256=digest,
        studied=len(rows),
        state=result["state"],
        global_blocks=result["global_blocks"],
        coverage=result["coverage"],
        individual=result["individual"],
        research=result["research"],
        ranks=result["ranks"],
        exclusions=Counter(reason for row in result["rows"] for reason in row["data"]),
        execution_authorized=False,
    )
    if details:
        output["instruments"] = [
            {key: row.get(key) for key in (
                "id", "symbol", "mic", "currency", "sector", "data", "strategy",
                "signal", "status", "event_candidates", "mkd550",
            )}
            for row in result["rows"]
        ]
    return output


def readiness(evidence):
    blocks = list(evidence["global_blocks"])
    blocks.extend(k for k, count in evidence["exclusions"].items() if count)
    if evidence["state"] != "ADMITTED" or not evidence["individual"]:
        blocks.append("UNIVERSE_INSUFFICIENT")
    if evidence.get("out_of_sample_approved") is not True:
        blocks.append("NO_INDEPENDENT_OUT_OF_SAMPLE_APPROVAL")
    if evidence.get("paper_eligible") is not True:
        blocks.append("NO_PAPER_ADMISSION")
    return blocks


def require_paper_review(digest):
    """Enforce the same evidence at every entry point, including direct CLI calls."""
    folder = Path(__file__).resolve().parents[2] / "admission-v2"
    evidence = review(folder)
    blocks = readiness(evidence)
    if evidence.get("reference_sha256") != digest:
        blocks.append("MEMBERSHIP_MISMATCH")
    if evidence.get("mode") != "prospective":
        blocks.append("PROSPECTIVE_REQUIRED")
    if blocks:
        raise ValueError("PAPER blocked " + ", ".join(sorted(set(blocks))))
