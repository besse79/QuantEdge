"""Capture forward-only active MKD listings after each market's publication cutoff.

This process writes only immutable, pending-approval files. It never writes to
MKD, the QuantEdge ledger, or the approval registry.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import subprocess
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from psycopg import IsolationLevel

from quantedge.calendar import exchange_sessions
from quantedge.universe_capture import capture_current_universe
from scripts.scheduled_scanner import (
    _latest_daily_report,
    _systemd_properties,
    _trigger_day,
    validate_mkd_report,
)

MIC_RE = re.compile(r"^[A-Z0-9]{4}$")
ACTIVE_MICS_SQL = """
SELECT DISTINCT x.mic
FROM public.instruments i
JOIN public.instrument_identifiers x ON x.instrument_id=i.id
WHERE i.status='active' AND x.provider='yahoo' AND x.currency IN ('EUR','USD')
  AND x.valid_from<=%s AND (x.valid_to IS NULL OR x.valid_to>%s)
ORDER BY x.mic
"""
_EXPECTED_NOT_READY = {
    "no completed session today; historical backfill is prohibited",
    "current exchange session is not closed and published yet",
}


def active_mics(connection, *, as_of):
    """List current EUR/USD Yahoo MICs from an explicitly read-only snapshot."""
    if getattr(connection, "read_only", None) is not True:
        raise ValueError("MarketDataHub connection must be explicitly read-only")
    with connection.cursor() as cursor:
        cursor.execute("SHOW transaction_read_only")
        state = cursor.fetchone()
        if not state or state[0] not in (True, "on", "true", "1"):
            raise ValueError("MarketDataHub transaction is not read-only")
        cursor.execute(ACTIVE_MICS_SQL, (as_of, as_of))
        rows = cursor.fetchall()
    mics = [row[0] for row in rows]
    if not mics or any(not isinstance(mic, str) or not MIC_RE.fullmatch(mic) for mic in mics):
        raise ValueError("MKD returned an empty or invalid active MIC set")
    if len(mics) != len(set(mics)):
        raise ValueError("MKD returned duplicate active MICs")
    return sorted(mics)


def _calendar_region(mic, now):
    sessions = exchange_sessions(mic, now.date() - timedelta(days=14), now.date())
    zone = sessions[-1].closes_at.tzinfo
    key = getattr(zone, "key", "")
    if key.startswith("Europe/"):
        return "europe"
    if key.startswith("America/"):
        return "us"
    raise ValueError(f"unsupported active exchange timezone for {mic}")


def capture_due_mics(connection, *, group, snapshot_dir, now=None,
                     mic_reader=active_mics, capture=capture_current_universe,
                     region_reader=_calendar_region):
    """Capture only markets whose same-local-day close/cutoff have passed."""
    now = now or datetime.now(timezone.utc)
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError("timezone-aware capture time required")
    if group not in ("europe", "us"):
        raise ValueError("capture group must be europe or us")
    results = []
    for mic in mic_reader(connection, as_of=now):
        if region_reader(mic, now) != group:
            continue
        try:
            result = capture(connection, mic=mic, output_dir=snapshot_dir, now=now)
        except ValueError as exc:
            if str(exc) not in _EXPECTED_NOT_READY:
                raise
            results.append({"mic": mic, "status": "skipped_no_closed_current_session"})
            continue
        results.append({**result, "status": result.get("status"),
                        "approval": "pending", "backtest_eligible": False,
                        "paper_eligible": False})
    return {"status": "success" if any(row["status"] in ("captured", "already_captured")
                                       for row in results) else "no_due_session",
            "group": group, "captured_at": now.isoformat(), "markets": results,
            "approval_performed": False, "paper_calls": 0, "ledger_writes": 0,
            "real_orders": 0}


def _price_only(error, report, today):
    if error.get("type") == "IncompleteYahooCandle":
        return True
    if error.get("type") != "IncompleteYahooHistory":
        return False
    # Require the structured gap receipt. Never infer gaps from free text.
    saved = error.get("saved")
    gaps = error.get("missing_sessions")
    if (not isinstance(saved, dict) or set(saved) != {"created", "unchanged", "revised"}
            or any(type(n) is not int or n < 0 for n in saved.values())
            or not isinstance(gaps, list) or not gaps or not all(isinstance(d, str) for d in gaps)
            or sorted(set(gaps)) != gaps or error.get("currency") not in ("EUR", "USD")):
        return False
    try:
        start = date.fromisoformat(report["start"])
        if not today - timedelta(days=7) <= start < today:
            return False
        expected = {str(s.day) for s in exchange_sessions(error["mic"], start, today)
                    if s.day < today}
        return set(gaps) < expected and sum(saved.values()) == len(expected) - len(gaps)
    except (KeyError, ValueError, TypeError):
        return False


def _require_same_day_mkd_success(*, evidence_dir, timer_unit, service_unit, now,
                                  runner=subprocess.run):
    utc_day = now.astimezone(timezone.utc).date()
    timer = _systemd_properties(timer_unit, ("LastTriggerUSec",), runner=runner)
    service = _systemd_properties(service_unit, ("ActiveState", "Result"), runner=runner)
    if service["ActiveState"] in ("active", "activating", "reloading"):
        raise RuntimeError("MKD daily collection is still running")
    triggered = _trigger_day(timer["LastTriggerUSec"])
    # The Tue-Sat EOD collector does not run on Monday. Only the identity
    # snapshot is independent of candles. Never attest EOD success here.
    if (utc_day.weekday() == 0 and triggered == utc_day - timedelta(days=2)
            and service["ActiveState"] in ("inactive", "failed")):
        return None
    if triggered != utc_day:
        raise RuntimeError("MKD daily timer has not triggered for the current UTC day")
    latest = _latest_daily_report(evidence_dir, utc_day)
    if latest is None:
        raise RuntimeError("same-day MKD daily report is missing")
    stamp, _path, report, _digest = latest
    if service == {"ActiveState": "failed", "Result": "exit-code"}:
        # A completed enumeration with only incomplete candles is evidence
        # of a price failure. Never pass it to consumers as a valid report.
        failed, errors = report.get("failed"), report.get("errors")
        expected = report.get("expected")
        if (13 <= stamp.hour and stamp <= now
                and report.get("end_exclusive") == utc_day.isoformat()
                and report.get("dry_run") is False and report.get("success") is False
                and type(expected) is int and expected > 0
                and type(report.get("processed")) is int and report["processed"] == expected
                and isinstance(failed, list) and 0 < len(failed) < expected
                and all(isinstance(symbol, str) and symbol for symbol in failed)
                and isinstance(errors, list) and errors
                and all(isinstance(e, dict) and _price_only(e, report, utc_day)
                        and e.get("symbol") in failed for e in errors)
                and {e["symbol"] for e in errors} == set(failed)):
            return None
    if service["ActiveState"] != "inactive" or service["Result"] != "success":
        raise RuntimeError("MKD daily collection has not succeeded")
    validate_mkd_report(report, utc_day=utc_day, stamp=stamp)
    return {"utc_day": utc_day.isoformat(), "generated_at": stamp.isoformat(),
            "success": True}


def _verify_identity_read(connection, now):
    database, observed, readonly = connection.execute(
        "SELECT current_database(), transaction_timestamp(), "
        "current_setting('transaction_read_only')").fetchone()
    day = observed.astimezone(timezone.utc).date()
    if (database != "market_data_hub" or readonly != "on" or observed.tzinfo is None
            or day != now.astimezone(timezone.utc).date()
            or abs((observed - now).total_seconds()) > 60):
        raise RuntimeError("current MKD identity read required")


def run_capture_cycle(*, group, dsn, snapshot_dir, evidence_dir, mkd_lock_path,
                      state_dir, timer_unit="mkd-daily-eod.timer",
                      service_unit="mkd-daily-eod.service", now=None,
                      runner=subprocess.run, connect=None):
    """Require scheduled EOD evidence, or current identity evidence under the shared lock."""
    now = now or datetime.now(timezone.utc)
    if not isinstance(dsn, str) or not dsn.strip():
        raise ValueError("MKD_DSN is required")
    if connect is None:
        import psycopg
        connect = psycopg.connect
    state = Path(state_dir)
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    if state.stat().st_mode & 0o077:
        raise PermissionError("capture state directory must have mode 0700")
    lock_fd = os.open(state / f"capture-{group}.lock", os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(lock_fd, "r+b") as run_lock:
        try:
            fcntl.flock(run_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("another QuantEdge universe capture owns the lock") from None
        _require_same_day_mkd_success(
            evidence_dir=evidence_dir, timer_unit=timer_unit,
            service_unit=service_unit, now=now, runner=runner)
        try:
            source_fd = os.open(mkd_lock_path, os.O_RDONLY)
        except OSError:
            raise RuntimeError("MKD daily collection lock is unavailable") from None
        with os.fdopen(source_fd, "rb") as source_lock:
            try:
                fcntl.flock(source_lock.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("MKD collection is concurrent with universe capture") from None
            # Recheck after taking the shared lock to close the race with a new
            # exclusive MKD collection starting after the first status check.
            mkd_report = _require_same_day_mkd_success(
                evidence_dir=evidence_dir, timer_unit=timer_unit,
                service_unit=service_unit, now=now, runner=runner)
            with connect(dsn, connect_timeout=5,
                         options="-c default_transaction_read_only=on -c statement_timeout=15000") as connection:
                connection.read_only = True
                connection.isolation_level = IsolationLevel.REPEATABLE_READ
                with connection.transaction():
                    if mkd_report is None:
                        # Bind the read to the database clock, not a supplied
                        # historical date. Each MIC snapshot hashes the actual
                        # active identifiers read in this same transaction.
                        _verify_identity_read(connection, now)
                    result = capture_due_mics(
                        connection, group=group, snapshot_dir=snapshot_dir, now=now)
            return {**result, "mkd_report": mkd_report,
                    "identity_only": mkd_report is None,
                    "execution_authorized": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--group", required=True, choices=("europe", "us"))
    parser.add_argument("--evidence-dir", default=os.environ.get("QE_MKD_EVIDENCE_DIR"))
    parser.add_argument("--mkd-lock", default=os.environ.get("QE_MKD_LOCK_FILE"))
    parser.add_argument("--snapshot-dir", default=os.environ.get("QE_UNIVERSE_SNAPSHOT_DIR"))
    parser.add_argument("--state-dir", default=os.environ.get("QE_UNIVERSE_CAPTURE_STATE_DIR"))
    parser.add_argument("--timer-unit", default=os.environ.get("QE_MKD_TIMER_UNIT", "mkd-daily-eod.timer"))
    parser.add_argument("--service-unit", default=os.environ.get("QE_MKD_SERVICE_UNIT", "mkd-daily-eod.service"))
    args = parser.parse_args(argv)
    if not all((args.evidence_dir, args.mkd_lock, args.snapshot_dir, args.state_dir)):
        raise SystemExit("QE MKD evidence/lock/snapshot/state paths are required")
    result = run_capture_cycle(
        group=args.group, dsn=os.environ.get("MKD_DSN"),
        snapshot_dir=args.snapshot_dir, evidence_dir=args.evidence_dir,
        mkd_lock_path=args.mkd_lock, state_dir=args.state_dir,
        timer_unit=args.timer_unit, service_unit=args.service_unit)
    print(json.dumps(result, sort_keys=True, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
