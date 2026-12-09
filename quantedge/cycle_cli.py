"""Run a PAPER cycle from a dated, independently approved membership manifest."""
import argparse
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import psycopg
from .calendar import exchange_sessions
from .universe import verify_membership
from .scanner import Candidate, scan, merge_qualified_reports
from .paper_cycle import run_cycle
from .paper_authorization import require_isolated_paper_configuration

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--manifest",required=True)
    parser.add_argument("--execution-day",required=True,type=date.fromisoformat)
    parser.add_argument("--execute-paper",action="store_true")
    args=parser.parse_args()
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
