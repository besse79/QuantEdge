"""Capture immutable, forward-only daily EUR/USD universe observations from MKD.

Each invocation records only the latest exchange session that closed today. It
never accepts an arbitrary historical date and never reconstructs prior members.
Captured files are pending review; a separate hash-confirmed approval action is
required before the backtest loader will accept them.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

from .calendar import exchange_sessions

UNIVERSE_SQL = """
SELECT DISTINCT i.id, x.symbol, x.mic, x.currency, x.provider
FROM public.instruments i
JOIN public.instrument_identifiers x ON x.instrument_id=i.id
WHERE i.status='active' AND x.provider='yahoo' AND x.mic=%s
  AND x.currency IN ('EUR','USD')
  AND x.valid_from<=%s AND (x.valid_to IS NULL OR x.valid_to>%s)
ORDER BY x.symbol, x.currency, i.id
"""


def _canonical(document):
    return json.dumps(document, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def _sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def _private_directory(path):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise PermissionError("snapshot and approval directories must be private (mode 0700)")
    return path


def _current_closed_session(mic, now):
    if not isinstance(mic, str) or re.fullmatch(r"[A-Z0-9]{4}", mic) is None:
        raise ValueError("four-character uppercase market MIC required")
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError("timezone-aware capture time required")
    sessions = exchange_sessions(mic, now.date()-timedelta(days=3), now.date()+timedelta(days=1))
    completed = [session for session in sessions if session.cutoff <= now]
    if not completed:
        raise ValueError("current exchange session is not closed and published yet")
    session = completed[-1]
    local_today = now.astimezone(session.closes_at.tzinfo).date()
    if session.day != local_today:
        raise ValueError("no completed session today; historical backfill is prohibited")
    if session.closes_at > session.cutoff or session.cutoff > now:
        raise ValueError("invalid or not-yet-published exchange session")
    return session


def _read_mkd_members(connection, *, mic, cutoff):
    if getattr(connection, "read_only", None) is not True:
        raise ValueError("MarketDataHub connection must be explicitly read-only")
    with connection.cursor() as cursor:
        cursor.execute("SHOW transaction_read_only")
        state = cursor.fetchone()
        if not state or state[0] not in (True, "on", "true", "1"):
            raise ValueError("MarketDataHub transaction is not read-only")
        cursor.execute(UNIVERSE_SQL, (mic, cutoff, cutoff))
        rows = cursor.fetchall()
    if not rows:
        raise ValueError("no active EUR/USD MKD listings for this market")
    members, seen = [], set()
    for iid, symbol, row_mic, currency, provider in rows:
        try:
            identity = str(UUID(str(iid)))
        except (ValueError, TypeError, AttributeError):
            raise ValueError("MKD returned an invalid instrument identifier") from None
        if (not isinstance(symbol, str) or not symbol.strip() or row_mic != mic
                or currency not in ("EUR", "USD") or provider != "yahoo"):
            raise ValueError("MKD returned an invalid or out-of-scope listing")
        member = {"instrument_id": identity, "symbol": symbol,
                  "mic": row_mic, "currency": currency, "provider": provider}
        key = (identity, symbol, row_mic, currency, provider)
        if key in seen:
            raise ValueError("duplicate MKD universe listing")
        seen.add(key)
        members.append(member)
    return sorted(members, key=lambda member: (
        member["symbol"], member["currency"], member["instrument_id"]))


def capture_current_universe(connection, *, mic, output_dir, now=None):
    """Capture exactly one current-day, completed session from read-only MKD."""
    now = now or datetime.now(timezone.utc)
    session = _current_closed_session(mic, now)
    members = _read_mkd_members(connection, mic=mic, cutoff=session.cutoff)
    source_digest = _sha256(_canonical({"query": "MKD active yahoo EUR/USD listings v1",
                                        "as_of": session.day.isoformat(),
                                        "mic": mic, "members": members}))
    document = {
        "schema_version": 1,
        "as_of": session.day.isoformat(),
        "captured_at": now.isoformat(),
        "session_close": session.closes_at.isoformat(),
        "available_after": session.cutoff.isoformat(),
        "mic": mic,
        "universe_kind": "MKD_ACTIVE_LISTINGS",
        "source_system": "MarketDataHub",
        "source_relation": "public.instruments+public.instrument_identifiers",
        "source_sha256": source_digest,
        "members": members,
    }
    raw = _canonical(document)
    root = _private_directory(output_dir)
    destination = root / mic / f"{session.day.isoformat()}.json"
    _private_directory(destination.parent)
    lock_path = destination.with_suffix(".json.lock")
    lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(lock_fd, "r+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        if destination.exists():
            existing = destination.read_bytes()
            try:
                previous = json.loads(existing)
                previous_capture = datetime.fromisoformat(previous["captured_at"])
                previous_close = datetime.fromisoformat(previous["session_close"])
                previous_cutoff = datetime.fromisoformat(previous["available_after"])
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise ValueError("existing universe snapshot is corrupt") from None
            except (KeyError, TypeError, ValueError):
                raise ValueError("existing universe snapshot is corrupt") from None
            if (not isinstance(previous, dict) or existing != _canonical(previous)
                    or previous.get("schema_version") != 1
                    or previous.get("universe_kind") != "MKD_ACTIVE_LISTINGS"
                    or previous.get("source_system") != "MarketDataHub"
                    or previous.get("source_relation") != "public.instruments+public.instrument_identifiers"
                    or previous.get("as_of") != session.day.isoformat()
                    or previous.get("mic") != mic or previous_close.utcoffset() is None
                    or previous_cutoff.utcoffset() is None or previous_capture.utcoffset() is None
                    or previous_close != session.closes_at or previous_cutoff != session.cutoff
                    or previous_capture < previous_cutoff or previous_capture > now
                    or previous_capture.astimezone(previous_close.tzinfo).date() != session.day
                    or previous.get("source_sha256") != _sha256(_canonical({
                        "query": "MKD active yahoo EUR/USD listings v1",
                        "as_of": session.day.isoformat(), "mic": mic,
                        "members": previous.get("members")}))):
                raise ValueError("existing universe snapshot is corrupt or incompatible")
            if (previous.get("source_sha256") != source_digest or previous.get("members") != members):
                raise FileExistsError("snapshot differs from first observation; immutable daily snapshot preserved")
            return {"as_of": session.day.isoformat(), "mic": mic,
                    "members": len(members), "sha256": _sha256(existing),
                    "status": "already_captured", "approval": "pending"}
        try:
            output_fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(output_fd, "wb") as output:
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
            directory_fd = os.open(destination.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except FileExistsError:
            raise FileExistsError("concurrent snapshot capture; retry and inspect existing file") from None
    return {"as_of": session.day.isoformat(), "mic": mic, "members": len(members),
            "sha256": _sha256(raw), "status": "captured", "approval": "pending"}


def approve_snapshot(*, snapshot_dir, approvals_path, mic, day, expected_sha256,
                     approver, now=None):
    """Approve one immutable capture only after an operator confirms its hash."""
    if not isinstance(mic, str) or re.fullmatch(r"[A-Z0-9]{4}", mic) is None:
        raise ValueError("four-character uppercase market MIC required")
    if type(day) is not date or not isinstance(approver, str) or not approver.strip():
        raise ValueError("valid approval date and approver required")
    if (not isinstance(expected_sha256, str) or len(expected_sha256) != 64
            or any(char not in "0123456789abcdef" for char in expected_sha256)):
        raise ValueError("lowercase SHA-256 approval value required")
    now = now or datetime.now(timezone.utc)
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError("timezone-aware approval time required")
    snapshot_path = Path(snapshot_dir) / mic / f"{day.isoformat()}.json"
    raw = snapshot_path.read_bytes()
    actual = _sha256(raw)
    if actual != expected_sha256:
        raise ValueError("approval hash does not match captured snapshot")
    try:
        snapshot = json.loads(raw)
        captured_at = datetime.fromisoformat(snapshot["captured_at"])
        available_after = datetime.fromisoformat(snapshot["available_after"])
        session_close = datetime.fromisoformat(snapshot["session_close"])
    except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError):
        raise ValueError("captured snapshot has invalid timestamp or JSON") from None
    if (snapshot.get("mic") != mic or snapshot.get("as_of") != day.isoformat()
            or captured_at.utcoffset() is None or available_after.utcoffset() is None
            or session_close.utcoffset() is None or session_close.date() != day
            or captured_at < available_after
            or captured_at.astimezone(session_close.tzinfo).date() != day
            or now < captured_at or snapshot.get("schema_version") != 1
            or snapshot.get("source_system") != "MarketDataHub"
            or snapshot.get("source_relation") != "public.instruments+public.instrument_identifiers"
            or snapshot.get("universe_kind") != "MKD_ACTIVE_LISTINGS"):
        raise ValueError("approval must follow a valid capture of the same market/session")
    members = snapshot.get("members")
    if not isinstance(members, list) or not members:
        raise ValueError("approval requires a non-empty MKD member set")
    try:
        seen_members = set()
        for member in members:
            instrument_id = str(UUID(member["instrument_id"]))
            if (member["mic"] != mic or member["currency"] not in ("EUR", "USD")
                    or member["provider"] != "yahoo" or not member["symbol"].strip()):
                raise ValueError
            key = (instrument_id, member["symbol"], member["mic"], member["currency"], member["provider"])
            if key in seen_members:
                raise ValueError
            seen_members.add(key)
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ValueError("approval requires valid EUR/USD Yahoo MKD listings") from None
    expected_source_hash = _sha256(_canonical({"query": "MKD active yahoo EUR/USD listings v1",
                                               "as_of": day.isoformat(), "mic": mic,
                                               "members": members}))
    if snapshot.get("source_sha256") != expected_source_hash:
        raise ValueError("approval source digest does not match captured MKD rows")

    registry = Path(approvals_path)
    _private_directory(registry.parent)
    lock_path = registry.with_suffix(registry.suffix + ".lock")
    lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(lock_fd, "r+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        if registry.exists():
            try:
                document = json.loads(registry.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                raise ValueError("approval registry is corrupt") from None
        else:
            document = {"schema_version": 1, "approvals": {}}
        approvals = document.get("approvals")
        if document.get("schema_version") != 1 or not isinstance(approvals, dict):
            raise ValueError("unsupported approval registry format")
        market_approvals = approvals.setdefault(mic, {})
        existing = market_approvals.get(day.isoformat())
        record = {"sha256": actual, "approver": approver.strip(), "approved_at": now.isoformat()}
        if existing is not None:
            if not isinstance(existing, dict) or existing.get("sha256") != actual:
                raise ValueError("conflicting approval already exists; registry is immutable")
            return {"mic": mic, "as_of": day.isoformat(), "sha256": actual,
                    "approver": existing.get("approver"), "status": "already_approved"}
        market_approvals[day.isoformat()] = record
        encoded = _canonical(document)
        fd, temporary_name = tempfile.mkstemp(prefix=registry.name + ".", dir=registry.parent)
        try:
            with os.fdopen(fd, "wb") as temporary:
                temporary.write(encoded)
                temporary.flush()
                os.fsync(temporary.fileno())
            os.replace(temporary_name, registry)
            directory_fd = os.open(registry.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            if os.path.exists(temporary_name):
                os.unlink(temporary_name)
    return {"mic": mic, "as_of": day.isoformat(), "sha256": actual,
            "approver": approver.strip(), "status": "approved"}


def main():
    parser = argparse.ArgumentParser(description="Capture or approve forward-only MKD universe snapshots")
    sub = parser.add_subparsers(dest="action", required=True)
    capture = sub.add_parser("capture")
    capture.add_argument("--mic", required=True)
    approve = sub.add_parser("approve")
    approve.add_argument("--mic", required=True)
    approve.add_argument("--day", required=True, type=date.fromisoformat)
    approve.add_argument("--sha256", required=True)
    approve.add_argument("--approver", required=True)
    args = parser.parse_args()
    output_dir = os.environ.get("QE_UNIVERSE_SNAPSHOT_DIR")
    approvals_path = os.environ.get("QE_UNIVERSE_APPROVALS")
    if args.action == "capture":
        import psycopg
        if not output_dir:
            raise SystemExit("QE_UNIVERSE_SNAPSHOT_DIR is required")
        with psycopg.connect(os.environ["MKD_DSN"], connect_timeout=5,
                             options="-c default_transaction_read_only=on -c statement_timeout=15000") as connection:
            connection.read_only = True
            connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            result = capture_current_universe(connection, mic=args.mic,
                                              output_dir=output_dir)
    else:
        if not output_dir or not approvals_path:
            raise SystemExit("QE_UNIVERSE_SNAPSHOT_DIR and QE_UNIVERSE_APPROVALS are required")
        result = approve_snapshot(snapshot_dir=output_dir, approvals_path=approvals_path,
                                  mic=args.mic, day=args.day,
                                  expected_sha256=args.sha256, approver=args.approver)
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
