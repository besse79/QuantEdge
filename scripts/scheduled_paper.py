"""Fail-closed daily PAPER orchestration; this script never calls a broker."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from quantedge.calendar import exchange_sessions
from quantedge.v2.receipt import claim
from quantedge.v2.review import require_paper_review
from quantedge.v2.membership import approved_manifest
from quantedge.v2.replay import unique
from quantedge.paper_authorization import (require_isolated_paper_configuration,
                                           require_observed_paper_configuration)
from scripts.scheduled_scanner import wait_for_mkd_success


def _private_directory(path):
    directory = Path(path)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if directory.stat().st_mode & 0o077:
        raise PermissionError("PAPER scheduler state directory must have mode 0700")
    return directory


def _atomic_json(path, value):
    path = Path(path)
    fd, temporary = tempfile.mkstemp(prefix=".paper-cycle-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(value, output, sort_keys=True, separators=(",", ":"), allow_nan=False)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _next_execution_day(manifest, now):
    if manifest.get("membership_verified") is not True:
        raise ValueError("membership manifest not independently approved")
    signal_day = date.fromisoformat(manifest["as_of"])
    if signal_day >= now.date() or (now.date() - signal_day).days > 14:
        raise ValueError("approved universe snapshot is outside the current execution window")
    if set(manifest.get("markets", {})) != {"SP500", "EURONEXT"}:
        raise ValueError("dated EUR/USD market universes are incomplete")
    mics = sorted({row["mic"] for members in manifest["markets"].values()
                   for row in members if row.get("currency") in ("EUR", "USD")})
    if not mics:
        raise ValueError("no EUR/USD market membership")
    sessions = []
    for mic in mics:
        available = exchange_sessions(mic, signal_day + timedelta(days=1),
                                      signal_day + timedelta(days=14))
        sessions.append(available[0])
    execution_days = {session.day for session in sessions}
    if len(execution_days) != 1:
        raise ValueError("mixed next sessions; PAPER execution blocked")
    execution_day = next(iter(execution_days))
    if execution_day != now.date():
        return None, "next-session execution date is not today; backdated or future cycle blocked"
    if any(session.cutoff > now for session in sessions):
        return None, "next-session execution evidence is not complete yet"
    return execution_day, None


def run_scheduled_paper(*, now=None, environ=None, runner=subprocess.run,
                        sleep_fn=None, monotonic_fn=None):
    env = os.environ if environ is None else environ
    config = require_isolated_paper_configuration(env)
    observed_mode = env.get("QE_PAPER_OBSERVED_MODE") == "1"
    if observed_mode:
        require_observed_paper_configuration(env)
    now = now or datetime.now(timezone.utc)
    if now.utcoffset() is None:
        raise ValueError("timezone-aware scheduler time required")
    evidence_dir = env.get("QE_MKD_EVIDENCE_DIR")
    mkd_lock_path = env.get("QE_MKD_LOCK_FILE")
    if not evidence_dir or not mkd_lock_path:
        raise ValueError("MKD evidence directory and shared collection lock are required")
    timer_unit = env.get("QE_MKD_TIMER_UNIT", "mkd-daily-eod.timer")
    service_unit = env.get("QE_MKD_SERVICE_UNIT", "mkd-daily-eod.service")
    wait_seconds = int(env.get("QE_MKD_WAIT_SECONDS", "5400"))
    poll_seconds = int(env.get("QE_MKD_POLL_SECONDS", "15"))
    state_dir = _private_directory(env.get(
        "QE_PAPER_STATE_DIR", str(Path.home() / ".local/state/quantedge-paper-cycle")))
    mkd = wait_for_mkd_success(
        evidence_dir=evidence_dir, timer_unit=timer_unit, service_unit=service_unit,
        utc_day=now.astimezone(timezone.utc).date(),
        paris_day=now.astimezone(ZoneInfo("Europe/Paris")).date(),
        wait_seconds=wait_seconds, poll_seconds=poll_seconds, runner=runner,
        sleep_fn=sleep_fn or __import__("time").sleep,
        monotonic_fn=monotonic_fn or __import__("time").monotonic)

    lock_fd = os.open(state_dir / "scheduler.lock", os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(lock_fd, "r+b") as cycle_lock:
        try:
            fcntl.flock(cycle_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("another PAPER scheduler owns the cycle lock") from None
        try:
            mkd_fd = os.open(mkd_lock_path, os.O_RDONLY)
        except OSError:
            raise RuntimeError("MKD collection lock is unavailable") from None
        with os.fdopen(mkd_fd, "rb") as mkd_lock:
            try:
                fcntl.flock(mkd_lock.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("MKD collection is concurrent with PAPER cycle") from None
            approved = env.get("MKD_APPROVED_MANIFEST_DIR") or env.get("QE_APPROVED_MANIFEST_DIR")
            if not approved:
                raise ValueError("explicit approved manifest directory required")
            manifest_dir = Path(approved)
            if not manifest_dir.is_absolute() or not manifest_dir.is_dir():
                raise ValueError("approved universe manifest directory is unavailable")
            last_error = None
            for path in sorted(manifest_dir.glob("*.json"), reverse=True):
                try:
                    if path.is_symlink() or not path.is_file():
                        raise ValueError("regular manifest file required")
                    raw = path.read_bytes()
                    manifest = json.loads(raw, object_pairs_hook=unique)
                    if observed_mode:
                        if manifest.get("membership_verified") is not True:
                            raise ValueError("membership manifest not independently approved")
                        manifest_day = date.fromisoformat(manifest["as_of"])
                        if manifest_day >= now.date() or (now.date() - manifest_day).days > 14:
                            raise ValueError("approved universe snapshot is outside the current window")
                        execution_day, blocked = now.astimezone(timezone.utc).date(), None
                    else:
                        execution_day, blocked = _next_execution_day(manifest, now)
                except (OSError, UnicodeDecodeError, json.JSONDecodeError,
                        KeyError, TypeError, ValueError) as exc:
                    last_error = str(exc)
                    continue
                if blocked:
                    return {"status": "not_ready", "reason": blocked,
                            "manifest_sha256": hashlib.sha256(raw).hexdigest(),
                            "execution_authorized": False}
                state_path = state_dir / f"{execution_day.isoformat()}.json"
                if state_path.exists():
                    try:
                        existing = json.loads(state_path.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError):
                        raise RuntimeError("existing PAPER cycle state is corrupt; refusing replay") from None
                    return {"status": "duplicate_skipped", "execution_day": execution_day.isoformat(),
                            "prior_status": existing.get("status"), "execution_authorized": False}
                digest = hashlib.sha256(raw).hexdigest()
                try:
                    require_paper_review(digest)
                    approved_manifest(path, digest, env.get("QE_MEMBERSHIP_APPROVALS"), now)
                except (ValueError, KeyError, TypeError, OSError) as exc:
                    last_error = str(exc)
                    continue
                state = {"status": "running", "execution_day": execution_day.isoformat(),
                         "started_at": now.isoformat(),
                         "manifest_sha256": hashlib.sha256(raw).hexdigest(),
                         "mkd_report_sha256": mkd["sha256"],
                         "execution_authorized": False}
                if observed_mode:
                    state["claim_sha256"] = claim(state)["claim_sha256"]
                claim_fd = os.open(state_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                with os.fdopen(claim_fd, "w", encoding="utf-8") as output:
                    json.dump(state, output, sort_keys=True, separators=(",", ":"), allow_nan=False)
                    output.flush()
                    os.fsync(output.fileno())
                try:
                    arguments = [sys.executable, "-m", "quantedge.cycle_cli",
                                 "--manifest", str(path), "--manifest-sha256", state["manifest_sha256"]]
                    if observed_mode:
                        arguments.extend(["--observed-paper", "--scheduler-day", state["execution_day"],
                                          "--claim-sha256", state["claim_sha256"]])
                    else:
                        arguments.extend(["--execution-day", execution_day.isoformat(),
                                          "--execute-paper"])
                    completed = runner(arguments, check=True, capture_output=True,
                        text=True, timeout=3600, env=dict(env))
                    result = json.loads(completed.stdout)
                    if result.get("status") not in ("recorded", "duplicate"):
                        raise RuntimeError("cycle CLI returned an unexpected status")
                    if observed_mode and (result.get("live_execution_authorized") is not False
                                          or result.get("execution_authorized") is not False):
                        raise RuntimeError("unverified PAPER-only result")
                    state.update(status="success", finished_at=datetime.now(timezone.utc).isoformat(),
                                 result_status=result["status"], cycle_fingerprint=result.get("cycle_fingerprint"),
                                 trade_count=len(result.get("orders", result.get("filled", []))),
                                 new_orders_pending=result.get("new_orders_pending", 0),
                                 paper_exclusions=result.get("paper_exclusions", []),
                                 pending_total=result.get("pending_total"),
                                 quality_status=result.get("quality_status", "unknown"),
                                 data_warning=result.get("data_warning", ""),
                                 mark=result.get("mark"), execution_authorized=False,
                                 live_execution_authorized=False)
                    _atomic_json(state_path, state)
                    return state
                except Exception as exc:
                    state.update(status="failed_closed", finished_at=datetime.now(timezone.utc).isoformat(),
                                 error=f"{type(exc).__name__}: {exc}", execution_authorized=False)
                    _atomic_json(state_path, state)
                    raise
            raise ValueError("no eligible approved universe: " + (last_error or "no manifests"))


def main():
    print(json.dumps(run_scheduled_paper(), sort_keys=True, default=str, allow_nan=False))


if __name__ == "__main__":
    main()
