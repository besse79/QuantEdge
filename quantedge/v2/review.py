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


def review(folder: Path, *, historical=False):
    """Use only the server-side report selected at deployment. No client proof inputs."""
    digest = (folder / "current.sha256").read_text("ascii").strip()
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("digest")
    with (folder / (digest + ".json")).open("rb") as stream:
        raw = stream.read(8 * 1024 * 1024)
    if len(raw) >= 8 * 1024 * 1024 or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("archive")
    source = json.loads(raw)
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
    return dict(
        version=2,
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
