"""Run a research-only momentum replay from local revision and session JSON."""
import argparse
import json
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path

from .offline_backtest import Revision, run_offline_backtests, run_offline_backtests_with_audit
from .mkd_backtest import OpeningEvidence
from .research import momentum_signal, performance
from .research_cli import parse_sessions


def parse_revisions(path):
    rows = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(rows, list) or not rows:
        raise ValueError("nonempty revision manifest required")
    return [Revision(day=date.fromisoformat(row["day"]), revision=row["revision"],
                     open=row["open"], close=row["close"], currency=row["currency"],
                     quality_status=row["quality_status"],
                     published_at=datetime.fromisoformat(row["published_at"]),
                     first_available_at=datetime.fromisoformat(row["first_available_at"]))
            for row in rows]


def parse_opening_evidence(path):
    rows = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        raise ValueError("opening evidence must be a list")
    evidence = {}
    for row in rows:
        day = date.fromisoformat(row["day"])
        if day in evidence:
            raise ValueError("duplicate opening evidence")
        evidence[day] = OpeningEvidence(
            row["price"], datetime.fromisoformat(row["observed_at"]),
            datetime.fromisoformat(row["available_at"]))
    return evidence


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revisions", required=True)
    parser.add_argument("--sessions", required=True)
    parser.add_argument("--currency", choices=("EUR", "USD"), required=True)
    parser.add_argument("--history-start", type=date.fromisoformat, required=True)
    parser.add_argument("--verify-calendar")
    parser.add_argument("--opening-evidence", help="JSON manifest of opening observations")
    parser.add_argument("--audit-history", action="store_true",
                        help="include selected revisions at each cutoff (can be large)")
    parser.add_argument("--cash", type=float, default=500.0)
    parser.add_argument("--fee", type=float, default=0.0)
    args = parser.parse_args(argv)
    replay = run_offline_backtests_with_audit if args.audit_history else run_offline_backtests
    output = replay(
        parse_revisions(args.revisions), currency=args.currency,
        history_start=args.history_start, sessions=parse_sessions(args.sessions),
        signals=(momentum_signal, lambda *_: True), initial_cash=args.cash,
        fee_per_order=args.fee, calendar_name=args.verify_calendar,
        opening_evidence=(parse_opening_evidence(args.opening_evidence)
                          if args.opening_evidence else None))
    if args.audit_history:
        (result, benchmark), audit = output
    else:
        result, benchmark = output
    metrics = performance(result, args.cash)
    metrics["benchmark"] = performance(benchmark, args.cash)
    metrics["excess_return"] = metrics["total_return"] - metrics["benchmark"]["total_return"]
    report = {"source": "OFFLINE_UNCERTIFIED_RESEARCH", "paper_eligible": False,
                      "execution_assumption": ("caller_supplied_opening_evidence"
                                               if args.opening_evidence else
                                               "retrospective_session_open"),
                      "metrics": metrics, "result": asdict(result),
                      "benchmark_result": asdict(benchmark)}
    if args.audit_history:
        report["history_audit"] = [asdict(snapshot) for snapshot in audit]
    print(json.dumps(report, default=lambda value: value.isoformat(), allow_nan=False))


if __name__ == "__main__":
    main()
