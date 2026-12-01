"""Offline, research-only replay of caller-supplied historical revisions.

Availability timestamps and prices are assertions supplied by the caller, not
certification. No network, database connection, or orders are involved.
"""
from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID

from .mkd_backtest import run_mkd_backtests


@dataclass(frozen=True)
class Revision:
    day: date
    revision: int
    open: float
    close: float
    currency: str
    quality_status: str
    published_at: datetime
    first_available_at: datetime


@dataclass(frozen=True)
class HistoryAudit:
    day: date
    cutoff: datetime
    revisions: tuple[Revision, ...]


class _HistoryCursor:
    def __init__(self, rows, audit):
        self.rows = rows
        self.audit = audit
        self.result = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params):
        _, _, start, end, published_cutoff, available_cutoff = params
        visible = [r for r in self.rows if start <= r.day <= end
                   and r.published_at <= published_cutoff
                   and r.first_available_at <= available_cutoff]
        latest = {}
        for row in visible:
            if row.day not in latest or row.revision > latest[row.day]:
                latest[row.day] = row.revision
        selected = tuple(r for r in sorted(visible, key=lambda r: r.day)
                         if r.revision == latest[r.day])
        if self.audit is not None:
            self.audit.append(HistoryAudit(end, published_cutoff, selected))
        # Preserve ties: load_history rejects duplicate latest revisions.
        self.result = [(r.day, r.open, r.close, r.currency, r.quality_status,
                        r.published_at, r.first_available_at)
                       for r in selected]

    def fetchall(self):
        return self.result


class _HistoryConnection:
    def __init__(self, rows, audit):
        self.rows = rows
        self.audit = [] if audit else None

    def cursor(self):
        return _HistoryCursor(self.rows, self.audit)


def run_offline_backtests(revisions, *, currency, history_start, sessions, signals,
                          initial_cash=500.0, fee_per_order=0.0,
                          calendar_name=None, opening_evidence=None,
                          sizing="signal_close"):
    """Replay revisions at each session cutoff; return research-only results.

    The iterable represents one instrument and one source. Revision numbers
    must be nonnegative integers; latest visible revision wins, with ties
    rejected by the normal history validation. Price and quality validation is
    applied to selected revisions at each cutoff, including invalid corrections.
    """
    results, _ = _run_offline_backtests(
        revisions, currency=currency, history_start=history_start, sessions=sessions,
        signals=signals, initial_cash=initial_cash, fee_per_order=fee_per_order,
        calendar_name=calendar_name, opening_evidence=opening_evidence, sizing=sizing,
        audit=False)
    return results


def run_offline_backtests_with_audit(revisions, *, currency, history_start, sessions, signals,
                                     initial_cash=500.0, fee_per_order=0.0,
                                     calendar_name=None, opening_evidence=None,
                                     sizing="signal_close"):
    """Return results and the selected revisions at each successful cutoff.

    The audit records caller assertions, not certified data or execution evidence.
    No partial audit is returned if validation or simulation fails.
    """
    return _run_offline_backtests(
        revisions, currency=currency, history_start=history_start, sessions=sessions,
        signals=signals, initial_cash=initial_cash, fee_per_order=fee_per_order,
        calendar_name=calendar_name, opening_evidence=opening_evidence, sizing=sizing,
        audit=True)


def _run_offline_backtests(revisions, *, currency, history_start, sessions, signals,
                           initial_cash, fee_per_order, calendar_name, opening_evidence,
                           sizing, audit):
    rows = tuple(revisions)
    for row in rows:
        if (not isinstance(row, Revision) or type(row.day) is not date
                or type(row.revision) is not int or row.revision < 0
                or not isinstance(row.published_at, datetime)
                or row.published_at.utcoffset() is None
                or not isinstance(row.first_available_at, datetime)
                or row.first_available_at.utcoffset() is None):
            raise ValueError("invalid revision metadata")
    connection = _HistoryConnection(rows, audit)
    results = run_mkd_backtests(
        connection, instrument_id=UUID(int=0), provider="offline",
        currency=currency, history_start=history_start, sessions=sessions,
        signals=signals, initial_cash=initial_cash, fee_per_order=fee_per_order,
        calendar_name=calendar_name, opening_evidence=opening_evidence, sizing=sizing)
    return results, tuple(connection.audit) if audit else ()
