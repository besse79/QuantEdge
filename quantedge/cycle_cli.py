"""Run a PAPER cycle from a dated, independently approved membership manifest."""
import argparse
from hashlib import sha256
from .v2.review import require_paper_review
import os
from .v2.membership import approved_manifest
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import psycopg
from .calendar import exchange_sessions
from .universe import verify_membership, verify_current_membership
from .scanner import (Candidate, scan, merge_qualified_reports,
                      scan_paper_simulation, merge_paper_simulation_reports)
from .paper_cycle import run_cycle
from .paper_authorization import (require_isolated_paper_configuration,
                                  require_observed_paper_configuration)
from .pending_paper_cycle import run_eod_paper_cycle
from .paper_benchmark import load_benchmark_policy, resolve_benchmarks

TEMPORARY_INCOMPLETE_PAPER_MEMBERS = {
    ("CSG.AS", "XAMS", "EUR"),
    ("FDXF", "XNYS", "USD"),
    ("HONA", "XNAS", "USD"),
    ("TPEIR.AT", "XATH", "EUR"),
}


def observed_paper_universe(manifest, current_membership, expected_ids):
    """Split the approved full membership into PAPER-eligible and named exclusions.

    Membership is verified before this function. Exclusions affect only this
    simulation cycle; they do not alter the approved manifest or MKD universe.
    Any unexplained membership mismatch still fails closed.
    """
    expected = {str(item) for item in expected_ids}
    candidates_by_mic = {}
    included = set()
    excluded = []
    seen = set()
    for members in manifest.get("markets", {}).values():
        for member in members:
            currency = member.get("currency")
            if currency not in ("EUR", "USD"):
                continue
            symbol, mic = member["symbol"], member["mic"]
            identity_key = (symbol, mic, currency)
            identity = current_membership.get(identity_key)
            if not isinstance(identity, dict):
                raise ValueError("current membership identity is missing")
            instrument = str(identity.get("instrument_id", ""))
            if not instrument or instrument not in expected or instrument in seen:
                raise ValueError("current membership does not partition approved universe")
            seen.add(instrument)
            if identity.get("symbol") != symbol or identity.get("mic") != mic \
                    or identity.get("currency") != currency:
                raise ValueError("current membership identity differs from approved member")
            if identity_key in TEMPORARY_INCOMPLETE_PAPER_MEMBERS:
                excluded.append({"instrument_id": instrument, "symbol": symbol,
                                 "mic": mic, "currency": currency,
                                 "reason_code": "TEMPORARILY_EXCLUDED_INCOMPLETE_MKD_HISTORY"})
                continue
            included.add(instrument)
            candidates_by_mic.setdefault(mic, []).append(
                Candidate(instrument, "yahoo", currency, identity))
    excluded_ids = {row["instrument_id"] for row in excluded}
    if seen != expected or included & excluded_ids or included | excluded_ids != expected:
        raise ValueError("PAPER member partition differs from approved membership")
    if not included:
        raise ValueError("no eligible members remain after temporary PAPER exclusions")
    excluded.sort(key=lambda row: (row["mic"], row["symbol"], row["instrument_id"]))
    return candidates_by_mic, included, excluded


def _latest_common_session(connection, expected_ids, mics, *, as_of):
    expected_ids = sorted(expected_ids)
    if not expected_ids:
        raise ValueError("empty independently verified market membership")
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT session_date
            FROM public.eod_bars
            WHERE instrument_id = ANY(%s) AND provider='yahoo'
              AND currency IN ('EUR','USD')
              AND published_at<=%s AND first_available_at<=%s AND ingested_at<=%s
              AND session_date<=%s::date
            GROUP BY session_date
            HAVING count(DISTINCT instrument_id)=%s
            ORDER BY session_date DESC
        """, (expected_ids, as_of, as_of, as_of, as_of, len(expected_ids)))
        possible_days = [row[0] for row in cursor.fetchall()]
    for day in possible_days:
        closes = {}
        for mic in sorted(mics):
            sessions = exchange_sessions(mic, day, day)
            if not sessions or sessions[0].closes_at > as_of:
                break
            closes[mic] = sessions[0].closes_at
        else:
            return day, closes
    raise ValueError("no common complete, closed EUR/USD EOD session in MKD")


def _run_observed_paper(manifest_path, expected=None, schedule=None):
    config = require_observed_paper_configuration()
    now = datetime.now(timezone.utc)
    expected = expected or sha256(Path(manifest_path).read_bytes()).hexdigest()
    require_paper_review(expected)
    manifest = approved_manifest(manifest_path, expected, os.environ.get("QE_MEMBERSHIP_APPROVALS"), now)
    if manifest.get("membership_verified") is not True:
        raise ValueError("membership manifest not independently approved")
    membership_day = date.fromisoformat(manifest["as_of"])
    benchmark_policy = load_benchmark_policy(
        config["benchmark_policy_file"], as_of=now)
    if membership_day >= now.date() or (now.date() - membership_day).days > 14:
        raise ValueError("independently approved manifest is outside its 14-day validity")
    provider = "yahoo"
    with psycopg.connect(config["mkd_dsn"]) as mkd, \
            psycopg.connect(config["paper_dsn"]) as paper:
        mkd.read_only = True
        mkd.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        expected = verify_membership(mkd, manifest, day=membership_day, provider=provider)
        current_membership = verify_current_membership(
            mkd, manifest, as_of=now, provider=provider, expected_ids=expected)
        candidates_by_mic, paper_expected, exclusions = observed_paper_universe(
            manifest, current_membership, expected)
        signal_day, closes = _latest_common_session(
            mkd, paper_expected, candidates_by_mic, as_of=now)
        reports = []
        for mic, candidates in sorted(candidates_by_mic.items()):
            benchmarks_by_currency = resolve_benchmarks(
                mkd, benchmark_policy, market_mic=mic,
                currencies={candidate.currency for candidate in candidates},
                as_of=now)
            reports.append(scan_paper_simulation(
                mkd, candidates, start=signal_day - timedelta(days=550),
                end=signal_day, as_of=now, session_close=closes[mic],
                calendar_name=mic,
                allow_staged_simulation=config["allow_staged_simulation"],
                benchmarks_by_currency=benchmarks_by_currency))
        report = merge_paper_simulation_reports(reports)
        report["paper_exclusions"] = exclusions
        result = run_eod_paper_cycle(
            mkd, paper, report, paper_expected, as_of=now,
            allow_staged_simulation=config["allow_staged_simulation"],
            fee=config["fee"], fractional=config["fractional"], schedule=schedule,
            authorized=True, fx_provider=config["fx_provider"])
        print(json.dumps(result, default=str, sort_keys=True, allow_nan=False))

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--manifest",required=True)
    parser.add_argument("--execution-day",type=date.fromisoformat)
    parser.add_argument("--execute-paper",action="store_true")
    parser.add_argument("--observed-paper",action="store_true")
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--claim-sha256")
    parser.add_argument("--scheduler-day", type=date.fromisoformat)
    args=parser.parse_args()
    schedule = None
    if args.claim_sha256 is not None or args.scheduler_day is not None:
        if not (args.observed_paper and args.manifest_sha256 and args.scheduler_day
                and args.claim_sha256 and len(args.claim_sha256) == 64):
            raise SystemExit("incomplete observed scheduler claim")
        schedule = dict(execution_day=args.scheduler_day.isoformat(), claim_sha256=args.claim_sha256)
    if args.observed_paper:
        if args.execute_paper or args.execution_day is not None:
            raise SystemExit("observed PAPER mode does not accept a retrospective execution date")
        _run_observed_paper(args.manifest, args.manifest_sha256, schedule)
        return
    if args.execution_day is None:
        raise SystemExit("--execution-day is required outside observed PAPER mode")
    if not args.execute_paper:
        raise SystemExit("PAPER execution disabled")
    config = require_isolated_paper_configuration()
    now=datetime.now(timezone.utc)
    digest = args.manifest_sha256 or sha256(Path(args.manifest).read_bytes()).hexdigest()
    require_paper_review(digest)
    manifest=approved_manifest(args.manifest, digest,
                               os.environ.get("QE_MEMBERSHIP_APPROVALS"), now)
    if manifest.get("membership_verified") is not True:
        raise ValueError("membership manifest not independently approved")
    day=date.fromisoformat(manifest["as_of"])
    if not day<args.execution_day or args.execution_day!=now.date():
        raise ValueError("execution must be the current next-session day; backdated PAPER cycles are disabled")
    provider="yahoo"
    with psycopg.connect(config["mkd_dsn"]) as mkd, psycopg.connect(config["paper_dsn"]) as paper:
        mkd.read_only=True
        mkd.isolation_level=psycopg.IsolationLevel.REPEATABLE_READ
        expected=verify_membership(mkd,manifest,day=day,provider=provider)
        verify_current_membership(mkd,manifest,as_of=now,provider=provider,expected_ids=expected)
        reports=[]
        sessions={}
        for mic in sorted({m["mic"] for members in manifest["markets"].values() for m in members if m["currency"] in ("EUR","USD")}):
            signal=exchange_sessions(mic,day,day)[0]
            next_session=exchange_sessions(mic,day+timedelta(days=1),day+timedelta(days=14))[0]
            if next_session.day!=args.execution_day or next_session.cutoff>now:
                raise ValueError("execution session not completed or mixed calendars")
            with mkd.cursor() as c:
                c.execute("""SELECT DISTINCT instrument_id,currency FROM public.instrument_identifiers
                WHERE provider=%s AND mic=%s AND currency IN ('EUR','USD')
                AND valid_from<=%s AND (valid_to IS NULL OR valid_to>%s)""",(provider,mic,day,day))
                candidates=[Candidate(str(i),provider,currency) for i,currency in c.fetchall() if str(i) in expected]
            report=scan(mkd,candidates,start=day-timedelta(days=550),end=day,as_of=signal.cutoff,session_close=signal.closes_at,calendar_name=mic)
            reports.append(report)
            for candidate in candidates:
                if candidate.instrument_id in sessions: raise ValueError("ambiguous listing")
                sessions[candidate.instrument_id]=dict(calendar=mic,signal_at=signal.cutoff.isoformat(),session_close=next_session.closes_at.isoformat(),execution_session=args.execution_day.isoformat())
        result=run_cycle(mkd,paper,merge_qualified_reports(reports),expected,sessions,as_of=now,fx_provider=provider,universe_verified=True,authorized=True)
        print(json.dumps(result,default=str,allow_nan=False))

if __name__=="__main__":
    main()
