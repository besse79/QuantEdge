"""Load operator-approved, dated constituent snapshots for honest backtests.

MKD identifier validity describes a listing's lifetime; it does not prove index or
strategy-universe membership. This module therefore requires a protected approval
registry that pins the SHA-256 of each original, provenance-bearing daily snapshot.
It never derives historical constituents from today's active universe.
"""
from __future__ import annotations

import hashlib
import json
from urllib.parse import urlsplit
from datetime import date, datetime
from pathlib import Path
from uuid import UUID


def load_approved_series(directory, approvals_path, *, mic, sessions):
    """Return exact per-session member snapshots or fail closed.

    Snapshot files are ``<directory>/<MIC>/<YYYY-MM-DD>.json``. The separately
    protected approval registry maps MIC/date to the SHA-256 of the exact snapshot
    bytes. It accepts both the original digest-only registry and the explicit v1
    approval record (hash, approver, timestamp). Files sourced from MKD retain the
    capture timestamp, relation and canonical query-result digest; independently
    sourced files retain HTTPS source provenance. Merely setting a membership flag
    is not sufficient.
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
    if isinstance(approvals_doc, dict) and approvals_doc.get("schema_version") == 1:
        root = approvals_doc.get("approvals")
        approvals = root.get(mic) if isinstance(root, dict) else None
    else:
        approvals = approvals_doc.get(mic) if isinstance(approvals_doc, dict) else None
    if not isinstance(approvals, dict):
        raise ValueError("no approved historical universe for market")

    series = {}
    identities = {}
    listings = {}
    for day in days:
        path = base / mic / f"{day.isoformat()}.json"
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            raise FileNotFoundError(f"dated universe snapshot missing: {day.isoformat()}") from None
        digest = hashlib.sha256(raw).hexdigest()
        approval = approvals.get(day.isoformat())
        approved_timestamp = None
        if isinstance(approval, dict):
            approved_at = approval.get("approved_at")
            if (approval.get("sha256") != digest or not isinstance(approval.get("approver"), str) or not approval["approver"].strip()
                    or not isinstance(approved_at, str)):
                raise ValueError(f"dated universe snapshot is not approved: {day.isoformat()}")
            try:
                approved_timestamp = datetime.fromisoformat(approved_at)
            except ValueError:
                raise ValueError(f"invalid universe approval timestamp: {day.isoformat()}") from None
            if approved_timestamp.utcoffset() is None:
                raise ValueError(f"invalid universe approval timestamp: {day.isoformat()}")
        elif approval != digest:
            raise ValueError(f"dated universe snapshot is not approved: {day.isoformat()}")
        try:
            doc = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError(f"invalid dated universe snapshot: {day.isoformat()}") from None
        if (not isinstance(doc, dict) or doc.get("schema_version") != 1
                or doc.get("as_of") != day.isoformat() or doc.get("mic") != mic
                or not isinstance(doc.get("source_sha256"), str)
                or len(doc["source_sha256"]) != 64
                or any(c not in "0123456789abcdef" for c in doc["source_sha256"])
                or not isinstance(doc.get("members"), list) or not doc["members"]):
            raise ValueError(f"dated universe snapshot lacks provenance or members: {day.isoformat()}")
        if doc.get("source_system") == "MarketDataHub":
            try:
                captured_at = datetime.fromisoformat(doc["captured_at"])
                session_close = datetime.fromisoformat(doc["session_close"])
                available_after = datetime.fromisoformat(doc["available_after"])
            except (KeyError, TypeError, ValueError):
                raise ValueError(f"MKD snapshot lacks capture timestamp: {day.isoformat()}") from None
            if (captured_at.utcoffset() is None or session_close.utcoffset() is None
                    or available_after.utcoffset() is None or session_close.date() != day
                    or available_after < session_close or captured_at < available_after
                    or captured_at.astimezone(session_close.tzinfo).date() != day
                    or doc.get("source_relation") != "public.instruments+public.instrument_identifiers"
                    or doc.get("universe_kind") != "MKD_ACTIVE_LISTINGS"):
                raise ValueError(f"MKD snapshot provenance is invalid: {day.isoformat()}")
            expected_source_hash = hashlib.sha256(json.dumps(
                {"query": "MKD active yahoo EUR/USD listings v1", "as_of": day.isoformat(),
                 "mic": mic, "members": doc["members"]}, sort_keys=True,
                separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()
            if doc["source_sha256"] != expected_source_hash:
                raise ValueError(f"MKD snapshot content hash mismatch: {day.isoformat()}")
            if isinstance(approval, dict) and approved_timestamp < captured_at:
                raise ValueError(f"approval predates capture: {day.isoformat()}")
            source_url = "MarketDataHub"
        elif (isinstance(doc.get("source_url"), str)
              and doc["source_url"].startswith("https://")):
            source_url = doc["source_url"]
            parsed = urlsplit(source_url)
            if not parsed.hostname or parsed.username or parsed.password:
                raise ValueError("invalid membership provenance")
        else:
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
            listing = symbol.strip().upper()
            if (listing != symbol or identities.setdefault(instrument_id, (listing, currency)) != (listing, currency)
                    or listings.setdefault(listing, instrument_id) != instrument_id):
                raise ValueError("ambiguous membership identity, dated lineage required")
            seen.add(key)
            members.append({"instrument_id": instrument_id, "symbol": symbol,
                            "mic": member_mic, "currency": currency})
        series[day] = {"approved_at": approved_timestamp, "snapshot_day": day,
                       "external": source_url != "MarketDataHub",
                       "members": tuple(members), "snapshot_sha256": digest,
                       "source_url": source_url, "source_sha256": doc["source_sha256"],
                       "universe_kind": doc.get("universe_kind", "external_membership")}
    return series
