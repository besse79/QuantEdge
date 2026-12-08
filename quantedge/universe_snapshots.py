"""Load operator-approved, dated constituent snapshots for honest backtests.

MKD identifier validity describes a listing's lifetime; it does not prove index or
strategy-universe membership. This module therefore requires a protected approval
registry that pins the SHA-256 of each original, provenance-bearing daily snapshot.
It never derives historical constituents from today's active universe.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path
from uuid import UUID


def load_approved_series(directory, approvals_path, *, mic, sessions):
    """Return exact per-session member snapshots or fail closed.

    Snapshot files are ``<directory>/<MIC>/<YYYY-MM-DD>.json``. The separately
    protected approval registry maps MIC/date to the SHA-256 of the exact snapshot
    bytes. Each file records its independent source URL, raw source digest and
    members (instrument_id, symbol, mic, currency). The registry must be provisioned
    by an operator after source/completeness review; merely setting a JSON flag is
    not sufficient.
    """
    if not isinstance(mic, str) or len(mic) != 4 or not mic.isascii() or not mic.isalnum():
        raise ValueError("invalid market MIC")
    days = tuple(sessions)
    if not days or any(type(day) is not date for day in days) or days != tuple(sorted(set(days))):
        raise ValueError("expected ordered unique exchange sessions")
    if not directory or not approvals_path:
        raise FileNotFoundError("approved dated universe snapshots are not configured")
    base, approvals_file = Path(directory), Path(approvals_path)
    try:
        approvals_doc = json.loads(approvals_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise FileNotFoundError("universe snapshot approval registry is unavailable") from None
    except (OSError, json.JSONDecodeError):
        raise ValueError("invalid universe snapshot approval registry") from None
    approvals = approvals_doc.get(mic) if isinstance(approvals_doc, dict) else None
    if not isinstance(approvals, dict):
        raise ValueError("no approved historical universe for market")

    series = {}
    for day in days:
        path = base / mic / f"{day.isoformat()}.json"
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            raise FileNotFoundError(f"dated universe snapshot missing: {day.isoformat()}") from None
        digest = hashlib.sha256(raw).hexdigest()
        if approvals.get(day.isoformat()) != digest:
            raise ValueError(f"dated universe snapshot is not approved: {day.isoformat()}")
        try:
            doc = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError(f"invalid dated universe snapshot: {day.isoformat()}") from None
        if (not isinstance(doc, dict) or doc.get("schema_version") != 1
                or doc.get("as_of") != day.isoformat() or doc.get("mic") != mic
                or not isinstance(doc.get("source_url"), str)
                or not doc["source_url"].startswith("https://")
                or not isinstance(doc.get("source_sha256"), str)
                or len(doc["source_sha256"]) != 64
                or any(c not in "0123456789abcdef" for c in doc["source_sha256"])
                or not isinstance(doc.get("members"), list) or not doc["members"]):
            raise ValueError(f"dated universe snapshot lacks provenance or members: {day.isoformat()}")
        members, seen = [], set()
        for item in doc["members"]:
            if not isinstance(item, dict):
                raise ValueError(f"invalid member row: {day.isoformat()}")
            try:
                instrument_id = str(UUID(item["instrument_id"]))
                symbol, member_mic, currency = item["symbol"], item["mic"], item["currency"]
            except (KeyError, TypeError, ValueError, AttributeError):
                raise ValueError(f"invalid member identity: {day.isoformat()}") from None
            if (not isinstance(symbol, str) or not symbol.strip() or member_mic != mic
                    or currency not in ("EUR", "USD")):
                raise ValueError(f"member outside EUR/USD market universe: {day.isoformat()}")
            key = (instrument_id, symbol, member_mic, currency)
            if key in seen:
                raise ValueError(f"duplicate universe member: {day.isoformat()}")
            seen.add(key)
            members.append({"instrument_id": instrument_id, "symbol": symbol,
                            "mic": member_mic, "currency": currency})
        series[day] = {"members": tuple(members), "snapshot_sha256": digest,
                       "source_url": doc["source_url"], "source_sha256": doc["source_sha256"]}
    return series
