"""Run a research-only momentum replay from local revision and session JSON."""
import argparse
import json
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path

from .offline_backtest import Revision, run_offline_backtests, run_offline_backtests_with_audit
from .mkd_backtest import OpeningEvidence
from .offline_fx import FXRevision, mark_to_eur, eur_mark_performance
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


def parse_fx_revisions(path):
    rows = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        raise ValueError("FX revisions must be a list")
    return [FXRevision(day=date.fromisoformat(row["day"]), revision=row["revision"],
                       base=row["base"], quote=row["quote"], rate=row["rate"],
                       quality_status=row["quality_status"],
                       published_at=datetime.fromisoformat(row["published_at"]),
                       first_available_at=datetime.fromisoformat(row["first_available_at"]))
            for row in rows]


def asdict_mark(mark):
    return dict(mark, fx_revision=asdict(mark["fx_revision"]) if mark["fx_revision"] else None)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revisions", required=True)
    parser.add_argument("--sessions", required=True)
    parser.add_argument("--currency", choices=("EUR", "USD"), required=True)
    parser.add_argument("--history-start", type=date.fromisoformat, required=True)
    parser.add_argument("--verify-calendar")
    parser.add_argument("--opening-evidence", help="JSON manifest of opening observations")
    parser.add_argument("--fx-revisions", help="uncertified EUR/USD revisions for EUR equity marks")
    parser.add_argument("--audit-history", action="store_true",
                        help="include selected revisions at each cutoff (can be large)")
    parser.add_argument("--cash", type=float, default=500.0)
    parser.add_argument("--fee", type=float, default=0.0)
    args = parser.parse_args(argv)
    replay = run_offline_backtests_with_audit if args.audit_history else run_offline_backtests
    opening_evidence = (parse_opening_evidence(args.opening_evidence)
                        if args.opening_evidence else None)
    sessions = parse_sessions(args.sessions)
    decisions = []

    def audited_signal(name, signal):
        def evaluate(history, day):
            target = signal(history, day)
            decisions.append({"day": day, "strategy": name, "target": target})
            return target
        return evaluate

    signals = (momentum_signal, lambda *_: True)
    if args.audit_history:
        signals = tuple(audited_signal(name, signal) for name, signal in
                        zip(("momentum", "buy_and_hold"), signals))
    output = replay(
        parse_revisions(args.revisions), currency=args.currency,
        history_start=args.history_start, sessions=sessions,
        signals=signals, initial_cash=args.cash,
        fee_per_order=args.fee, calendar_name=args.verify_calendar,
        opening_evidence=opening_evidence)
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
    if args.fx_revisions:
        fx_rows = parse_fx_revisions(args.fx_revisions)
        strategy_marks = mark_to_eur(result, sessions, fx_rows, currency=args.currency)
        benchmark_marks = mark_to_eur(benchmark, sessions, fx_rows, currency=args.currency)
        eur_metrics = eur_mark_performance(strategy_marks, result)
        eur_metrics["benchmark"] = eur_mark_performance(benchmark_marks, benchmark)
        eur_metrics["excess_return"] = eur_metrics["total_return"] - eur_metrics["benchmark"]["total_return"]
        report["eur_valuation"] = {
            "kind": "research_only_mark_to_market_no_fx_execution",
            "metrics": eur_metrics,
            "strategy": [asdict_mark(mark) for mark in strategy_marks],
            "benchmark": [asdict_mark(mark) for mark in benchmark_marks],
        }
    if args.audit_history:
        report["run_parameters"] = {
            "currency": args.currency, "history_start": args.history_start,
            "calendar_name": args.verify_calendar, "initial_cash": args.cash,
            "fee_per_order": args.fee, "sizing": "signal_close",
            "sessions": [asdict(session) for session in sessions],
        }
        report["history_audit"] = [asdict(snapshot) for snapshot in audit]
        report["decision_audit"] = decisions
        # Record the price used for every possible execution, including days on
        # which neither strategy trades. The historical revision and opening
        # observation are separate assertions with different availability times.
        report["execution_audit"] = []
        for session, snapshot in zip(sessions[1:], audit[1:]):
            revision = next(row for row in snapshot.revisions if row.day == session.day)
            evidence = opening_evidence[session.day] if opening_evidence is not None else None
            report["execution_audit"].append({
                "day": session.day,
                "opens_at": session.opens_at,
                "price": evidence.price if evidence is not None else revision.open,
                "source": ("caller_supplied_opening_evidence" if evidence is not None
                           else "retrospective_session_open"),
                "opening_evidence": asdict(evidence) if evidence is not None else None,
                "history_revision": asdict(revision),
                "history_cutoff": snapshot.cutoff,
            })
    print(json.dumps(report, default=lambda value: value.isoformat(), allow_nan=False))


if __name__ == "__main__":
    main()
