"""Read-only daily QuantEdge scan after a successful same-day MKD cycle.

This process calls only local QuantEdge health, universe and research routes. It has no PAPER, portfolio,
ledger, or broker calls. A private daily claim plus flock prevents duplicate runs;
the shared MKD lock prevents a collection from starting while scans are reading.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from collections import Counter
from datetime import date, datetime, time as wall_time, timezone, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

MARKETS = None  # Resolve the current active EUR/USD universe from MKD on each run.
MARKET_MIC_RE = re.compile(r"^[A-Z0-9]{4}$")
REPORT_RE = re.compile(r"^daily-(\d{8}T\d{6}Z)\.json$")
DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")


def _json_bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def _private_directory(path):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.stat().st_mode & 0o077:
        raise PermissionError("scanner state directory must have mode 0700")
    return path


def _read_mkd_bus(unit, names):
    """Use the same user manager via its explicit local session address."""
    from zoneinfo import ZoneInfo
    fields = {
        "mkd-daily-eod.timer": {"LastTriggerUSec": "Timer"},
        "mkd-daily-eod.service": {"ActiveState": "Unit", "Result": "Service"},
    }
    if unit not in fields or not names or not set(names) <= fields[unit].keys():
        raise ValueError("unexpected upstream property")
    interface = "org.freedesktop.systemd1"

    def query(operation, *args):
        data = subprocess.check_output(
            ["busctl", f"--address=unix:path=/run/user/{os.getuid()}/bus",
             "--json=short", operation, interface, *args],
            timeout=8, text=True, stderr=subprocess.PIPE)
        return json.loads(data)["data"]

    paths = query("call", "/org/freedesktop/systemd1", interface + ".Manager",
                  "GetUnit", "s", unit)
    if not isinstance(paths, list) or len(paths) != 1 or not isinstance(paths[0], str):
        raise RuntimeError("invalid upstream unit")
    values = {}
    for name in names:
        kind = fields[unit][name]
        value = query("get-property", paths[0], interface + "." + kind, name)
        if name == "LastTriggerUSec":
            if type(value) is not int or value < 0:
                raise RuntimeError("invalid timer timestamp")
            value = (datetime.fromtimestamp(value // 1000000, ZoneInfo("Europe/Paris"))
                     .isoformat(sep=" ") if value else "(null)")
        if not isinstance(value, str) or not value:
            raise RuntimeError("invalid systemd property")
        values[name] = value
    return values


def _systemd_properties(unit, names, *, runner=subprocess.run):
    try:
        completed = runner(["systemctl", "--user", "show", unit,
                            *[f"--property={name}" for name in names]],
                           capture_output=True, text=True, timeout=10, check=True)
    except subprocess.CalledProcessError as error:
        if ("Failed to connect to bus" not in str(error.stderr)
                or unit not in ("mkd-daily-eod.timer", "mkd-daily-eod.service")):
            raise
        return _read_mkd_bus(unit, names)
    result = {}
    for line in completed.stdout.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            result[key] = value
    missing = set(names) - result.keys()
    if missing:
        raise RuntimeError(f"systemd omitted {unit} properties: {sorted(missing)}")
    return result


def _trigger_day(value):
    if not value or value == "(null)":
        return None
    match = DATE_RE.search(value)
    if not match:
        raise RuntimeError("could not parse MKD timer LastTriggerUSec")
    return date.fromisoformat(match.group(1))


def _latest_daily_report(evidence_dir, utc_day):
    reports = []
    for path in Path(evidence_dir).glob("daily-*.json"):
        match = REPORT_RE.fullmatch(path.name)
        if not match:
            continue
        stamp = datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        if stamp.date() == utc_day:
            reports.append((stamp, path))
    if not reports:
        return None
    stamp, path = max(reports, key=lambda pair: pair[0])
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            meta = os.fstat(stream.fileno())
            if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid()
                    or meta.st_mode & 0o022):
                raise RuntimeError("untrusted MKD report file")
            raw = stream.read()
        report = json.loads(raw)
    except (OSError, json.JSONDecodeError):
        raise RuntimeError(f"MKD report is unreadable: {path.name}") from None
    return stamp, path, report, hashlib.sha256(raw).hexdigest()


def validate_mkd_report(report, *, utc_day, stamp, min_start_utc="13:00"):
    expected_start = datetime.combine(utc_day, wall_time.fromisoformat(min_start_utc), timezone.utc)
    if stamp < expected_start:
        raise RuntimeError("latest daily MKD report predates today's scheduled collection")
    if report.get("end_exclusive") != utc_day.isoformat():
        raise RuntimeError("MKD report end_exclusive is not today's UTC date")
    if (report.get("success") is not True or report.get("dry_run", False) is not False
            or report.get("errors", []) != []):
        raise RuntimeError("MKD report success is not true")
    expected, processed, failed = report.get("expected"), report.get("processed"), report.get("failed")
    if (type(expected) is not int or expected < 1 or type(processed) is not int
            or processed != expected or not isinstance(failed, list) or failed):
        raise RuntimeError("MKD report has incomplete coverage or residual failed identifiers")


def wait_for_mkd_success(*, evidence_dir, timer_unit, service_unit, utc_day,
                         paris_day, wait_seconds=5400, poll_seconds=15,
                         runner=subprocess.run, sleep_fn=time.sleep,
                         monotonic_fn=time.monotonic, research_fallback=False):
    """Wait for the scheduled MKD completion; never start the MKD service."""
    deadline = monotonic_fn() + wait_seconds
    while True:
        try:
            timer = _systemd_properties(timer_unit, ("LastTriggerUSec",), runner=runner)
            service = _systemd_properties(service_unit, ("ActiveState", "Result"), runner=runner)
        except subprocess.CalledProcessError as exc:
            if (not research_fallback or os.environ.get("QE_ENABLE_PAPER") != "0"
                    or "Failed to connect to bus" not in str(exc.stderr)):
                raise
            latest = _latest_daily_report(evidence_dir, utc_day)
            if latest:
                stamp, path, report, digest = latest
                validate_mkd_report(report, utc_day=utc_day, stamp=stamp)
                if (report.get("dry_run") is not False or report.get("errors") != []
                        or report.get("start") != (utc_day - timedelta(days=7)).isoformat()
                        or path.is_symlink() or path.stat().st_uid != os.getuid()
                        or path.stat().st_mode & 0o022):
                    raise RuntimeError("untrusted MKD completion evidence")
                return dict(path=str(path), sha256=digest, report=report,
                            generated_at=stamp.isoformat(), source="MKD_REPORT_WITHOUT_USER_BUS")
            if monotonic_fn() >= deadline:
                raise TimeoutError("MKD completion unavailable without user bus")
            sleep_fn(poll_seconds)
            continue
        active = service["ActiveState"] in ("active", "activating", "reloading")
        if not active and service["ActiveState"] == "failed":
            raise RuntimeError("MKD daily service is in failed state")
        trigger_day = _trigger_day(timer["LastTriggerUSec"])
        if service["ActiveState"] == "inactive" and trigger_day == paris_day:
            if service["Result"] != "success":
                raise RuntimeError(f"MKD daily service result is {service['Result']!r}")
            latest = _latest_daily_report(evidence_dir, utc_day)
            if latest is not None:
                stamp, path, report, digest = latest
                scheduled_start = datetime.combine(utc_day, wall_time(13, 0), timezone.utc)
                if stamp >= scheduled_start:
                    validate_mkd_report(report, utc_day=utc_day, stamp=stamp)
                    return {"path": str(path), "sha256": digest, "report": report,
                            "generated_at": stamp.isoformat()}
        if monotonic_fn() >= deadline:
            raise TimeoutError("timed out waiting for today's successful MKD cycle/report")
        sleep_fn(poll_seconds)


def _request_json(opener, base_url, path, *, payload=None, timeout=90):
    url = base_url.rstrip("/") + path
    data = None if payload is None else _json_bytes(payload)
    request = Request(url, data=data, method="GET" if data is None else "POST",
                      headers={} if data is None else {"Content-Type": "application/json"})
    try:
        with opener(request, timeout=timeout) as response:
            raw = response.read()
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"QuantEdge API request failed for {path}: {type(exc).__name__}") from None
    try:
        result = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RuntimeError(f"QuantEdge API returned invalid JSON for {path}") from None
    if not isinstance(result, dict):
        raise RuntimeError(f"QuantEdge API returned a non-object response for {path}")
    return result


def _summarize_scan(mic, report, *, now):
    if report.get("scanner_mode") != "MKD_QUALIFIED_ONLY" or report.get("paper_eligible") is not False:
        raise RuntimeError(f"{mic} scan did not retain the qualified-only research contract")
    try:
        end = date.fromisoformat(report["end"])
        as_of = datetime.fromisoformat(report["as_of"])
    except (KeyError, TypeError, ValueError):
        raise RuntimeError(f"{mic} scan has no valid session/provenance date") from None
    if end > now.astimezone(timezone.utc).date() or as_of.utcoffset() is None or as_of > now:
        raise RuntimeError(f"{mic} scan contains a future session/observation")
    ranked, rejected = report.get("ranked"), report.get("rejected")
    if not isinstance(ranked, list) or not isinstance(rejected, list):
        raise RuntimeError(f"{mic} scan report is incomplete")
    unique = report.get("unique_candidates")
    if type(unique) is not int or unique != len(ranked) + len(rejected):
        raise RuntimeError(f"{mic} scan candidate counts are inconsistent")
    return {"mic": mic, "end": end.isoformat(), "as_of": as_of.isoformat(),
            "unique_candidates": unique,
            "ranked_count": len(ranked), "rejected_count": len(rejected),
            "rejection_reasons": dict(sorted(Counter(
                row.get("reason_code", "unknown") for row in rejected).items())),
            "quality_statuses": sorted({str(row.get("quality_status")) for row in rejected}),
            "scanner_mode": report["scanner_mode"], "paper_eligible": False}


def _summarize_observed_research(mic, report, *, now):
    if (report.get("source") != "MKD_MIXED_RESEARCH"
            or report.get("scanner_mode") != "MKD_UNVERIFIED_RESEARCH_ONLY"
            or report.get("paper_eligible") is not False
            or report.get("backtest_eligible") is not False
            or report.get("certified") is not False
            or report.get("research_only") is not True):
        raise RuntimeError(f"{mic} observed scan did not retain the unverified research contract")
    try:
        end = date.fromisoformat(report["end"])
        as_of = datetime.fromisoformat(report["as_of"])
    except (KeyError, TypeError, ValueError):
        raise RuntimeError(f"{mic} observed scan has no valid session/provenance date") from None
    if (end >= now.astimezone(timezone.utc).date()
            or as_of.utcoffset() is None or as_of > now):
        raise RuntimeError(f"{mic} observed scan contains a future or same-day bar")
    ranked, rejected = report.get("ranked"), report.get("rejected")
    unique = report.get("unique_candidates")
    if (not isinstance(ranked, list) or not isinstance(rejected, list)
            or type(unique) is not int or unique != len(ranked)+len(rejected)):
        raise RuntimeError(f"{mic} observed scan candidate counts are inconsistent")
    for row in ranked:
        provenance = row.get("signal_provenance") if isinstance(row, dict) else None
        if (not isinstance(row, dict)
                or row.get("paper_eligible") is not False
                or row.get("backtest_eligible") is not False
                or row.get("certified") is not False
                or row.get("research_only") is not True
                or not isinstance(row.get("research_warning"), str)
                or "RESEARCH ONLY" not in row["research_warning"]
                or not isinstance(provenance, dict)
                or provenance.get("point_in_time_verified") is not False
                or provenance.get("paper_eligible") is not False
                or not isinstance(provenance.get("bars_sha256"), str)
                or len(provenance["bars_sha256"]) != 64):
            raise RuntimeError(f"{mic} observed scan contains an unsafe ranked row")
    return {"mic": mic, "end": end.isoformat(), "as_of": as_of.isoformat(),
            "unique_candidates": unique, "ranked_count": len(ranked),
            "rejected_count": len(rejected),
            "rejection_reasons": dict(sorted(Counter(
                row.get("reason_code", "unknown") for row in rejected).items())),
            "quality_statuses": sorted({str(row.get("quality_status"))
                                         for row in ranked+rejected}),
            "scanner_mode": report["scanner_mode"], "paper_eligible": False,
            "backtest_eligible": False, "certified": False}


def run_daily_scan(*, api_base, evidence_dir, state_dir, mkd_lock_path,
                   timer_unit="mkd-daily-eod.timer", service_unit="mkd-daily-eod.service",
                   markets=None, now=None, wait_seconds=5400, poll_seconds=15,
                   runner=subprocess.run, opener=urlopen, sleep_fn=time.sleep,
                   monotonic_fn=time.monotonic,
                   now_fn=lambda: datetime.now(timezone.utc)):
    parsed = urlparse(api_base)
    if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost"):
        raise ValueError("scanner API must be local HTTP only")
    if os.environ.get("QE_ENABLE_PAPER", "0") != "0":
        raise RuntimeError("read-only scanner scheduler requires QE_ENABLE_PAPER=0")
    now = now or datetime.now(timezone.utc)
    if now.utcoffset() is None:
        raise ValueError("timezone-aware scheduler time required")
    utc_day = now.astimezone(timezone.utc).date()
    paris_day = now.astimezone(ZoneInfo("Europe/Paris")).date()
    directory = _private_directory(state_dir)
    state_path = directory / f"{utc_day.isoformat()}.json"
    lock_fd = os.open(directory / "scanner.lock", os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(lock_fd, "r+b") as run_lock:
        try:
            fcntl.flock(run_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("another QuantEdge daily scan owns the lock") from None
        if state_path.exists():
            try:
                previous = json.loads(state_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                raise RuntimeError("existing daily scan state is corrupt; refusing duplicate run") from None
            if previous.get("status") == "success":
                return {"status": "duplicate_skipped", "state": str(state_path)}
            raise RuntimeError("a prior daily scan claim exists; refusing automatic replay")

        state = {"date_utc": utc_day.isoformat(), "started_at": now.isoformat(),
                 "status": "running", "api": api_base, "markets": [],
                 "execution_authorized": False}
        fd = os.open(state_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as output:
            output.write(_json_bytes(state))
            output.flush()
            os.fsync(output.fileno())
        try:
            mkd = wait_for_mkd_success(evidence_dir=evidence_dir, timer_unit=timer_unit,
                                       service_unit=service_unit, utc_day=utc_day,
                                       paris_day=paris_day, wait_seconds=wait_seconds,
                                       poll_seconds=poll_seconds, runner=runner,
                                       sleep_fn=sleep_fn, monotonic_fn=monotonic_fn, research_fallback=True)
            state["mkd_report"] = {key: mkd[key] for key in ("path", "sha256", "generated_at")}
            # Shared flock coordinates with MKD's exclusive daily-eod.lock. If a
            # collection raced with the status check, fail rather than scan it.
            try:
                source_fd = os.open(mkd_lock_path, os.O_RDONLY)
            except OSError:
                raise RuntimeError("MKD daily collection lock is unavailable") from None
            with os.fdopen(source_fd, "rb") as source_lock:
                try:
                    fcntl.flock(source_lock.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise RuntimeError("MKD collection is concurrent with scanner startup") from None
                latest = _latest_daily_report(evidence_dir, utc_day)
                if not latest or latest[3] != mkd["sha256"] or str(latest[1]) != mkd["path"]:
                    raise RuntimeError("MKD evidence changed before shared lock")
                if mkd.get("source") == "MKD_REPORT_WITHOUT_USER_BUS":
                    state["mkd_report"]["source"] = mkd["source"]
                health = _request_json(opener, api_base, "/health", timeout=10)
                if health.get("status") != "ok" or health.get("mode") != "research_only":
                    raise RuntimeError("QuantEdge API is not healthy in research_only mode")
                scan_now = now_fn()
                if (scan_now.utcoffset() is None or scan_now.astimezone(timezone.utc).date() != utc_day
                        or latest[0] > scan_now):
                    raise RuntimeError("scanner clock crossed UTC session date or is naive")
                if markets is None:
                    universe = _request_json(opener, api_base, "/scan-markets", timeout=20)
                    items = universe.get("markets")
                    if (universe.get("source") != "MarketDataHub"
                            or universe.get("scope") != "active_yahoo_equities_EUR_USD"
                            or not isinstance(items, list) or not items):
                        raise RuntimeError("QuantEdge API returned an invalid MKD market universe")
                    resolved = []
                    counts = {}
                    for item in items:
                        if not isinstance(item, dict):
                            raise RuntimeError("MKD market universe contains an invalid entry")
                        mic, count = item.get("mic"), item.get("active_instruments")
                        candidate_count = item.get("active_scan_candidates")
                        if (not isinstance(mic, str) or not MARKET_MIC_RE.fullmatch(mic)
                                or type(count) is not int or count < 1
                                or type(candidate_count) is not int or candidate_count < count
                                or mic in counts):
                            raise RuntimeError("MKD market universe contains invalid or duplicate MICs")
                        resolved.append(mic)
                        counts[mic] = {"active_instruments": count,
                                       "active_scan_candidates": candidate_count}
                    total = universe.get("active_market_instruments")
                    total_candidates = universe.get("active_scan_candidates")
                    if (resolved != sorted(resolved) or universe.get("market_count") != len(resolved)
                            or type(total) is not int
                            or total != sum(item["active_instruments"] for item in counts.values())
                            or type(total_candidates) is not int
                            or total_candidates != sum(item["active_scan_candidates"]
                                                       for item in counts.values())):
                        raise RuntimeError("MKD market universe counts or ordering are inconsistent")
                    markets = tuple(resolved)
                    state["mkd_universe"] = {"scope": universe["scope"],
                                               "market_count": len(markets),
                                               "active_market_instruments": total,
                                               "active_scan_candidates": total_candidates,
                                               "active_instruments_by_market": counts}
                state["scan_reports"] = {}
                state["observed_research_reports"] = {}
                for mic in markets:
                    report = _request_json(opener, api_base, "/scan", payload={"mic": mic})
                    summary = _summarize_scan(mic, report, now=scan_now)
                    expected_candidates = state.get("mkd_universe", {}).get(
                        "active_instruments_by_market", {}).get(mic, {}).get(
                            "active_scan_candidates")
                    if expected_candidates is not None and summary["unique_candidates"] != expected_candidates:
                        raise RuntimeError(f"{mic} qualified scan does not reconcile with the MKD candidate universe")
                    summary["report_sha256"] = hashlib.sha256(_json_bytes(report)).hexdigest()
                    observed = _request_json(opener, api_base, "/research-scan",
                                             payload={"mic": mic}, timeout=600)
                    received_at = now_fn()
                    if (received_at.utcoffset() is None or received_at < scan_now or
                            received_at.astimezone(timezone.utc).date() != utc_day):
                        raise RuntimeError("invalid observed research response clock")
                    observed_summary = _summarize_observed_research(
                        mic, observed, now=received_at)
                    if expected_candidates is not None and observed_summary["unique_candidates"] != expected_candidates:
                        raise RuntimeError(f"{mic} observed scan does not reconcile with the MKD candidate universe")
                    observed_summary["report_sha256"] = hashlib.sha256(
                        _json_bytes(observed)).hexdigest()
                    summary["observed_research"] = observed_summary
                    state["markets"].append(summary)
                    state["scan_reports"][mic] = report
                    state["observed_research_reports"][mic] = observed
                    _atomic_replace(state_path, state)
            state["status"] = "success"
            state["finished_at"] = datetime.now(timezone.utc).isoformat()
            state["scanner_calls"] = len(state["markets"])
            state["paper_calls"] = 0
            state["ledger_writes"] = 0
        except Exception as exc:
            state["status"] = "failed_closed"
            state["finished_at"] = datetime.now(timezone.utc).isoformat()
            state["error"] = f"{type(exc).__name__}: {exc}"
            _atomic_replace(state_path, state)
            raise
        _atomic_replace(state_path, state)
        return {"status": state["status"], "state": str(state_path),
                "markets": state["markets"], "mkd_report": state["mkd_report"]}


def _atomic_replace(path, state):
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(_json_bytes(state))
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def main():
    try:
        result = run_daily_scan(
            api_base=os.environ.get("QE_API_BASE", "http://127.0.0.1:8012"),
            evidence_dir=os.environ.get("QE_MKD_EVIDENCE_DIR", "/home/benoit/market-data-hub/evidence"),
            state_dir=os.environ.get("QE_SCAN_STATE_DIR", str(Path.home()/".local/state/quantedge-daily-scan")),
            mkd_lock_path=os.environ.get("QE_MKD_LOCK_FILE", "/home/benoit/market-data-hub/evidence/daily-eod.lock"),
            timer_unit=os.environ.get("QE_MKD_TIMER_UNIT", "mkd-daily-eod.timer"),
            service_unit=os.environ.get("QE_MKD_SERVICE_UNIT", "mkd-daily-eod.service"),
            wait_seconds=int(os.environ.get("QE_MKD_WAIT_SECONDS", "5400")),
            poll_seconds=int(os.environ.get("QE_MKD_POLL_SECONDS", "15")))
        print(json.dumps(result, sort_keys=True, allow_nan=False), flush=True)
    except Exception as exc:
        print(json.dumps({"status": "failed_closed", "error": f"{type(exc).__name__}: {exc}"}),
              file=sys.stderr, flush=True)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
