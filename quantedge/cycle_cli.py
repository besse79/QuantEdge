"""Run a PAPER cycle from a dated, independently approved membership manifest."""
import argparse
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import psycopg
from .calendar import exchange_sessions
from .universe import verify_membership
from .scanner import (Candidate, scan, merge_qualified_reports,
                      scan_paper_simulation, merge_paper_simulation_reports)
from .paper_cycle import run_cycle
from .paper_authorization import (require_isolated_paper_configuration,
                                  require_observed_paper_configuration)
from .pending_paper_cycle import run_eod_paper_cycle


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
              AND published_at<=%s AND first_available_at<=%s
              AND session_date<=%s::date
            GROUP BY session_date
            HAVING count(DISTINCT instrument_id)=%s
            ORDER BY session_date DESC
        """, (expected_ids, as_of, as_of, as_of, len(expected_ids)))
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


def _run_observed_paper(manifest_path):
    config = require_observed_paper_configuration()
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    if manifest.get("membership_verified") is not True:
        raise ValueError("membership manifest not independently approved")
    membership_day = date.fromisoformat(manifest["as_of"])
    now = datetime.now(timezone.utc)
    if membership_day >= now.date() or (now.date() - membership_day).days > 14:
        raise ValueError("independently approved manifest is outside its 14-day validity")
    provider = "yahoo"
    with psycopg.connect(config["mkd_dsn"]) as mkd, \
            psycopg.connect(config["paper_dsn"]) as paper:
        mkd.read_only = True
        mkd.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        expected = verify_membership(mkd, manifest, day=membership_day, provider=provider)
        candidates_by_mic = {}
        for members in manifest["markets"].values():
            for member in members:
                if member.get("currency") not in ("EUR", "USD"):
                    continue
                mic = member["mic"]
                with mkd.cursor() as cursor:
                    cursor.execute("""
                        SELECT instrument_id FROM public.instrument_identifiers
                        WHERE provider=%s AND symbol=%s AND mic=%s AND currency=%s
                          AND valid_from<=%s AND (valid_to IS NULL OR valid_to>%s)
                    """, (provider, member["symbol"], mic, member["currency"],
                          membership_day, membership_day))
                    rows = cursor.fetchall()
                if len(rows) != 1 or str(rows[0][0]) not in expected:
                    raise ValueError("ambiguous or unverified market identity")
                candidates_by_mic.setdefault(mic, []).append(
                    Candidate(str(rows[0][0]), provider, member["currency"]))
        signal_day, closes = _latest_common_session(
            mkd, expected, candidates_by_mic, as_of=now)
        reports = []
        for mic, candidates in sorted(candidates_by_mic.items()):
            reports.append(scan_paper_simulation(
                mkd, candidates, start=signal_day - timedelta(days=550),
                end=signal_day, as_of=now, session_close=closes[mic],
                calendar_name=mic,
                allow_staged_simulation=config["allow_staged_simulation"]))
        report = merge_paper_simulation_reports(reports)
        result = run_eod_paper_cycle(
            mkd, paper, report, expected, as_of=now,
            allow_staged_simulation=config["allow_staged_simulation"],
            authorized=True)
        print(json.dumps(result, default=str, sort_keys=True, allow_nan=False))

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--manifest",required=True)
    parser.add_argument("--execution-day",type=date.fromisoformat)
    parser.add_argument("--execute-paper",action="store_true")
    parser.add_argument("--observed-paper",action="store_true")
    args=parser.parse_args()
    if args.observed_paper:
        if args.execute_paper or args.execution_day is not None:
            raise SystemExit("observed PAPER mode does not accept a retrospective execution date")
        _run_observed_paper(args.manifest)
        return
    if args.execution_day is None:
        raise SystemExit("--execution-day is required outside observed PAPER mode")
    if not args.execute_paper:
        raise SystemExit("PAPER execution disabled")
    config = require_isolated_paper_configuration()
    manifest=json.loads(Path(args.manifest).read_text())
    if manifest.get("membership_verified") is not True:
        raise ValueError("membership manifest not independently approved")
    day=date.fromisoformat(manifest["as_of"])
    now=datetime.now(timezone.utc)
    if not day<args.execution_day or args.execution_day!=now.date():
        raise ValueError("execution must be the current next-session day; backdated PAPER cycles are disabled")
    provider="yahoo"
    with psycopg.connect(config["mkd_dsn"]) as mkd, psycopg.connect(config["paper_dsn"]) as paper:
        mkd.read_only=True
        mkd.isolation_level=psycopg.IsolationLevel.REPEATABLE_READ
        expected=verify_membership(mkd,manifest,day=day,provider=provider)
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
