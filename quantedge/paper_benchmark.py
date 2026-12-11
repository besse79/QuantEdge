"""Explicit, operator-approved PAPER benchmark identities; no MIC inference."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
import re
import stat
from pathlib import Path
from uuid import UUID

from .scanner import Candidate


def load_benchmark_policy(path, *, as_of):
    """Load a private v1 benchmark map and pin its bytes for trade provenance."""
    if not isinstance(as_of, datetime) or as_of.utcoffset() is None:
        raise ValueError("timezone-aware benchmark policy cutoff required")
    if not isinstance(path, str) or not path:
        raise ValueError("explicit PAPER benchmark policy path is required")
    policy_path = Path(path)
    try:
        info = policy_path.lstat()
        raw = policy_path.read_bytes()
    except OSError as exc:
        raise ValueError("PAPER benchmark policy is unavailable") from exc
    if (stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode)
            or stat.S_IMODE(info.st_mode) & 0o077):
        raise ValueError("PAPER benchmark policy must be a private regular file")
    def reject_duplicate_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate key in PAPER benchmark policy")
            result[key] = value
        return result

    try:
        document = json.loads(raw, object_pairs_hook=reject_duplicate_keys)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("PAPER benchmark policy is invalid JSON") from exc
    if (not isinstance(document, dict) or document.get("schema_version") != 1
            or document.get("source") != "operator_approved_quantedge_paper_benchmarks"
            or not isinstance(document.get("approved_by"), str)
            or not document["approved_by"].strip()):
        raise ValueError("PAPER benchmark policy lacks explicit approval provenance")
    try:
        approved_at = datetime.fromisoformat(document["approved_at"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("PAPER benchmark approval timestamp is invalid") from exc
    if approved_at.utcoffset() is None or approved_at > as_of:
        raise ValueError("PAPER benchmark policy is not yet approved")
    mappings = document.get("benchmarks")
    if not isinstance(mappings, dict) or not mappings:
        raise ValueError("PAPER benchmark map is empty")
    for market, currencies in mappings.items():
        if (not isinstance(market, str) or re.fullmatch(r"[A-Z0-9]{4}", market) is None
                or not isinstance(currencies, dict) or not currencies
                or not set(currencies) <= {"EUR", "USD"}):
            raise ValueError("PAPER benchmark map has invalid market or currency keys")
        for currency, identity in currencies.items():
            if not isinstance(identity, dict):
                raise ValueError("PAPER benchmark identity must be an object")
            try:
                instrument_id = str(UUID(identity["instrument_id"]))
                symbol, mic = identity["symbol"], identity["mic"]
                provider, row_currency = identity["provider"], identity["currency"]
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError("PAPER benchmark identity is incomplete") from exc
            if (not isinstance(symbol, str) or not symbol.strip()
                    or not isinstance(mic, str)
                    or re.fullmatch(r"[A-Z0-9]{4}", mic) is None
                    or provider != "yahoo" or row_currency != currency):
                raise ValueError("PAPER benchmark identity or currency is invalid")
            identity["instrument_id"] = instrument_id
    return {"document": document,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "approved_at": approved_at.isoformat(),
            "approved_by": document["approved_by"]}


def resolve_benchmarks(connection, policy, *, market_mic, currencies, as_of):
    """Resolve configured identities against active MKD listings at the cutoff."""
    document = policy["document"]
    rows = document["benchmarks"].get(market_mic)
    requested = set(currencies)
    if (not rows or not requested or not requested <= {"EUR", "USD"}
            or not requested <= set(rows)):
        raise ValueError("explicit PAPER benchmark is missing for market/currency")
    result = {}
    with connection.cursor() as cursor:
        for currency in sorted(requested):
            expected = rows[currency]
            cursor.execute("""
                SELECT i.id,x.symbol,x.mic,x.currency,x.provider,
                       x.valid_from,x.valid_to,i.status
                FROM public.instruments i
                JOIN public.instrument_identifiers x ON x.instrument_id=i.id
                WHERE i.id=%s AND x.provider=%s AND x.symbol=%s
                  AND x.mic=%s AND x.currency=%s
            """, (expected["instrument_id"], expected["provider"],
                  expected["symbol"], expected["mic"], currency))
            listings = cursor.fetchall()
            active = []
            for listing in listings:
                iid, symbol, mic, row_currency, provider, valid_from, valid_to, status = listing
                if isinstance(valid_from, datetime):
                    valid_from_ok = valid_from.utcoffset() is not None and valid_from <= as_of
                else:
                    valid_from_ok = valid_from <= as_of.date()
                if valid_to is None:
                    valid_to_ok = True
                elif isinstance(valid_to, datetime):
                    valid_to_ok = valid_to.utcoffset() is not None and valid_to > as_of
                else:
                    valid_to_ok = valid_to > as_of.date()
                if (status == "active" and valid_from_ok and valid_to_ok
                        and str(UUID(str(iid))) == expected["instrument_id"]):
                    active.append(listing)
            if len(active) != 1:
                raise ValueError("configured PAPER benchmark is not a unique active MKD identity")
            iid, symbol, mic, row_currency, provider, valid_from, valid_to, status = active[0]
            identity = {
                "instrument_id": str(UUID(str(iid))), "symbol": symbol,
                "mic": mic, "currency": row_currency, "provider": provider,
                "valid_from": valid_from.isoformat(),
                "valid_to": valid_to.isoformat() if valid_to is not None else None,
                "instrument_status": status, "valid_at": as_of.isoformat(),
                "benchmark_policy": {
                    "source": document["source"],
                    "approved_by": policy["approved_by"],
                    "approved_at": policy["approved_at"],
                    "sha256": policy["sha256"],
                    "market_mic": market_mic,
                },
            }
            result[currency] = Candidate(identity["instrument_id"], provider,
                                         row_currency, identity)
    return result


def require_benchmark_policy_configuration(environ=None):
    env = os.environ if environ is None else environ
    path = env.get("QE_PAPER_BENCHMARKS_FILE")
    if not path:
        raise ValueError("explicit per-market EUR/USD PAPER benchmark policy is required")
    return path
