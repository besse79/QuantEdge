"""Read-only research CLI; explicit exchange calendar manifest, no broker."""
import argparse
import json
import math
import os
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path
from .mkd_backtest import Session
from .research import run_momentum

def parse_sessions(path):
    rows = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(rows, list) or not rows:
        raise ValueError("nonempty session manifest required")
    return [Session(date.fromisoformat(r["day"]),
                    datetime.fromisoformat(r["opens_at"]),
                    datetime.fromisoformat(r["cutoff"]),
                    datetime.fromisoformat(r["closes_at"])) for r in rows]

def main():
    import sys
    args = sys.argv[1:]
    if args == ["--private-v13"]:
        from .research_v13 import scan
        try:
            print(json.dumps(scan(json.load(sys.stdin)), allow_nan=False, sort_keys=True))
        except (ValueError, KeyError, TypeError, ArithmeticError, IndexError) as error:
            sys.exit(f"Invalid research panel: {error}")
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instrument-id", required=True)
    parser.add_argument("--provider", required=True)
    parser.add_argument("--currency", required=True, choices=("EUR", "USD"))
    parser.add_argument("--history-start", required=True, type=date.fromisoformat)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--sessions")
    source.add_argument("--calendar")
    parser.add_argument("--verify-calendar", help="verify a session manifest against this exchange calendar")
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat)
    parser.add_argument("--publication-delay", type=int, default=120)
    parser.add_argument("--cash", type=float, default=500)
    parser.add_argument("--fee", type=float, default=0)
    args = parser.parse_args()
    if args.calendar and args.verify_calendar:
        parser.error("--verify-calendar is only used with --sessions")
    if args.calendar:
        if args.start is None or args.end is None:
            parser.error("--calendar requires --start and --end")
        from .calendar import exchange_sessions
        sessions = exchange_sessions(args.calendar, args.start, args.end,
                                     publication_delay_minutes=args.publication_delay)
    else:
        sessions = parse_sessions(args.sessions)
    if not math.isfinite(args.cash) or args.cash <= 0:
        parser.error('--cash must be finite and positive')
    if not math.isfinite(args.fee) or args.fee < 0:
        parser.error('--fee must be finite and nonnegative')
    if args.history_start > min(s.day for s in sessions):
        parser.error('--history-start must not follow the first session')
    import psycopg
    with psycopg.connect(os.environ["MKD_DSN"]) as connection:
        connection.read_only = True
        connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        result, metrics = run_momentum(connection, instrument_id=args.instrument_id,
            provider=args.provider, currency=args.currency, history_start=args.history_start,
            sessions=sessions, initial_cash=args.cash, fee_per_order=args.fee,
            calendar_name=args.calendar or args.verify_calendar, sizing="signal_close")
    print(json.dumps({"metrics": metrics, "result": asdict(result)},
                     default=lambda value: value.isoformat(), allow_nan=False))

if __name__ == "__main__":
    main()
