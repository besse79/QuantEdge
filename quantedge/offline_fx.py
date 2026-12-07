"""Research-only EUR marks from caller-supplied point-in-time FX revisions.

Rates are assertions, not certified data. This module performs no I/O and does
not convert cash, execute trades, or qualify a report for PAPER.
"""
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation


@dataclass(frozen=True)
class FXRevision:
    day: date
    revision: int
    base: str
    quote: str
    rate: object
    quality_status: str
    published_at: datetime
    first_available_at: datetime


def mark_to_eur(result, sessions, revisions, *, currency, max_age_days=4):
    """Mark each native-currency equity snapshot in EUR at its session cutoff.

    EUR/USD means USD per EUR; USD/EUR means EUR per USD. Select the most
    recent effective day, then its greatest visible revision. Ambiguous latest
    rows, invalid corrections and stale rates fail closed. Values are marks,
    not a simulation of FX trades or EUR-funded execution.
    """
    sessions, rows = tuple(sessions), tuple(revisions)
    if currency not in ('EUR', 'USD') or type(max_age_days) is not int or max_age_days < 0:
        raise ValueError('invalid FX valuation parameters')
    if len(result.snapshots) != len(sessions):
        raise ValueError('snapshot and session mismatch')
    for row in rows:
        if (not isinstance(row, FXRevision) or type(row.day) is not date
                or type(row.revision) is not int or row.revision < 0
                or (row.base, row.quote) not in (('EUR', 'USD'), ('USD', 'EUR'))
                or not isinstance(row.published_at, datetime) or row.published_at.utcoffset() is None
                or not isinstance(row.first_available_at, datetime) or row.first_available_at.utcoffset() is None):
            raise ValueError('invalid FX revision metadata')
    marks = []
    for snapshot, session in zip(result.snapshots, sessions):
        cutoff = session.cutoff
        if (snapshot.day != session.day or not isinstance(cutoff, datetime)
                or cutoff.utcoffset() is None or session.day > cutoff.date()):
            raise ValueError('snapshot and session mismatch')
        selected = None
        rate = Decimal(1)
        if currency == 'USD':
            visible = [r for r in rows if r.day <= session.day
                       and r.published_at <= cutoff and r.first_available_at <= cutoff]
            if not visible:
                raise ValueError('missing or ambiguous FX revision')
            latest_day = max(r.day for r in visible)
            day_rows = [r for r in visible if r.day == latest_day]
            latest = {pair: max(r.revision for r in day_rows if (r.base, r.quote) == pair)
                      for pair in {(r.base, r.quote) for r in day_rows}}
            candidates = [r for r in day_rows if r.revision == latest[(r.base, r.quote)]]
            if len(candidates) != 1:
                raise ValueError('missing or ambiguous FX revision')
            selected = candidates[0]
            try:
                quoted = Decimal(str(selected.rate))
            except (InvalidOperation, ValueError, TypeError) as exc:
                raise ValueError('invalid or stale FX revision') from exc
            if (selected.day < session.day - timedelta(days=max_age_days)
                    or selected.published_at.date() < selected.day
                    or selected.published_at > selected.first_available_at
                    or selected.quality_status != 'valid' or not quoted.is_finite() or quoted <= 0):
                raise ValueError('invalid or stale FX revision')
            rate = Decimal(1) / quoted if selected.base == 'EUR' else quoted
        equity = Decimal(str(snapshot.equity)) * rate
        if not equity.is_finite() or equity < 0:
            raise ValueError('invalid equity')
        marks.append({'day': snapshot.day, 'cutoff': cutoff, 'native_equity': str(snapshot.equity),
                      'eur_per_unit': str(rate), 'equity_eur': str(equity), 'fx_revision': selected})
    return tuple(marks)


def eur_mark_performance(marks, result):
    """Measure EUR-marked equity from the first cutoff to the last.

    No initial FX conversion is assumed. The first mark is the baseline;
    subsequent marks determine returns, including currency movements.
    """
    from .research import _performance_values

    marks = tuple(marks)
    if not marks or len(marks) != len(result.snapshots):
        raise ValueError('snapshot and mark mismatch')
    values = []
    for mark, snapshot in zip(marks, result.snapshots):
        if mark['day'] != snapshot.day:
            raise ValueError('snapshot and mark mismatch')
        try:
            value = float(Decimal(mark['equity_eur']))
        except (InvalidOperation, ValueError, TypeError, OverflowError) as exc:
            raise ValueError('invalid EUR equity') from exc
        values.append(value)
    metrics = _performance_values(values, len(result.trades))
    metrics['baseline_day'] = marks[0]['day']
    metrics['end_day'] = marks[-1]['day']
    return metrics
