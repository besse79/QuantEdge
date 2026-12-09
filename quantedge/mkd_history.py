"""Read-only MKD point-in-time history adapter (DB-API PostgreSQL connection)."""
from datetime import date, datetime, timezone
from decimal import Decimal
from math import isfinite
from uuid import UUID
from .backtest import Bar

SQL = """
SELECT session_date, open, close, currency, quality_status,
       published_at, first_available_at
FROM (
    SELECT session_date, open, close, currency,
           quality_status, published_at, first_available_at,
           rank() OVER (PARTITION BY session_date ORDER BY revision DESC NULLS LAST) AS revision_rank
    FROM public.eod_bars
    WHERE instrument_id = %s AND provider = %s
      AND session_date BETWEEN %s AND %s
      AND published_at <= %s AND first_available_at <= %s
) AS history
WHERE revision_rank = 1
ORDER BY session_date
"""

PAPER_SQL = """
SELECT session_date, open, close, currency, quality_status,
       published_at, first_available_at, revision
FROM (
    SELECT session_date, open, close, currency, quality_status,
           published_at, first_available_at, revision,
           rank() OVER (PARTITION BY session_date ORDER BY revision DESC NULLS LAST) AS revision_rank
    FROM public.eod_bars
    WHERE instrument_id = %s AND provider = %s
      AND session_date BETWEEN %s AND %s
      AND published_at <= %s AND first_available_at <= %s
) AS history
WHERE revision_rank = 1
ORDER BY session_date
"""

def load_history(connection, *, instrument_id, provider, currency, start, end, as_of, end_session_close=None, session_closes=None, known_session_closes=None):
    """Load a single instrument/provider/currency as known at a fixed cutoff.

    Use a dedicated read-only MKD connection. A fixed cutoff is suitable for
    a snapshot, not for generating signals at earlier historical cutoffs.
    """
    instrument_id = UUID(str(instrument_id))
    if type(start) is not date or type(end) is not date or start > end:
        raise ValueError("invalid session range")
    if not isinstance(as_of, datetime) or as_of.utcoffset() is None or end > as_of.date() or as_of > datetime.now(timezone.utc):
        raise ValueError("invalid point-in-time cutoff")
    if end_session_close is not None and (
            not isinstance(end_session_close, datetime) or end_session_close.utcoffset() is None
            or end_session_close.date() != end or end_session_close > as_of):
        raise ValueError("invalid session close")
    if not isinstance(provider, str) or not provider.strip():
        raise ValueError("provider required")
    if currency not in ("EUR", "USD"):
        raise ValueError("invalid currency")
    for closes in (session_closes, known_session_closes):
        if closes is None:
            continue
        for day, close in closes.items():
            if (type(day) is not date or not isinstance(close, datetime)
                    or close.utcoffset() is None or close.date() != day):
                raise ValueError("invalid exchange session closes")
    with connection.cursor() as cursor:
        cursor.execute(SQL, (str(instrument_id), provider, start, end, as_of, as_of))
        rows = cursor.fetchall()
    if not rows:
        raise ValueError("no qualified history available")
    bars = []
    for day, opening, closing, row_currency, quality, published, available in rows:
        if quality != "valid":
            # Preserve the source quality decision in the caller's exclusion
            # report.  This is diagnostic only; staged rows stay ineligible.
            raise ValueError(f"unqualified MKD history: quality_status={quality}")
        if (row_currency != currency or
                not isinstance(published, datetime) or published.utcoffset() is None or
                not isinstance(available, datetime) or available.utcoffset() is None or
                not published <= available <= as_of or type(day) is not date or
                (session_closes is not None and
                 (day not in session_closes or published < session_closes[day])) or
                (known_session_closes is not None and day in known_session_closes
                 and published < known_session_closes[day]) or
                (day == end and end_session_close is not None and published < end_session_close) or
                not start <= day <= end or day > published.date()):
            raise ValueError("unqualified MKD history")
        if bars and day <= bars[-1].day:
            raise ValueError("duplicate or unordered MKD session")
        if isinstance(opening, bool) or isinstance(closing, bool):
            raise ValueError("invalid MKD prices")
        try:
            prices = (float(opening), float(closing))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("invalid MKD prices") from exc
        if not all(isfinite(p) and p > 0 for p in prices):
            raise ValueError("invalid MKD prices")
        bars.append(Bar(day, *prices))
    return tuple(bars)


def load_paper_history(connection, *, instrument_id, provider, currency, start, end,
                       as_of, session_closes, end_session_close,
                       allow_staged_simulation=False):
    """Load complete point-in-time EOD history for PAPER-only simulation.

    Staged rows are returned only with explicit opt-in and retain their original
    status. The caller must additionally prove exact exchange-calendar coverage
    before producing a signal. This function never qualifies or rewrites data.
    """
    instrument_id = UUID(str(instrument_id))
    if (type(start) is not date or type(end) is not date or start > end
            or not isinstance(as_of, datetime) or as_of.utcoffset() is None
            or end > as_of.date() or as_of > datetime.now(timezone.utc)
            or currency not in ("EUR", "USD") or not isinstance(provider, str)
            or not provider.strip() or type(allow_staged_simulation) is not bool):
        raise ValueError("invalid PAPER history request")
    if (not isinstance(session_closes, dict) or not session_closes
            or any(type(day) is not date or not isinstance(close, datetime)
                   or close.utcoffset() is None or close.date() != day
                   for day, close in session_closes.items())):
        raise ValueError("complete exchange calendar required for PAPER history")
    if (not isinstance(end_session_close, datetime) or end_session_close.utcoffset() is None
            or end_session_close.date() != end or end_session_close > as_of):
        raise ValueError("invalid PAPER signal session close")
    with connection.cursor() as cursor:
        cursor.execute(PAPER_SQL, (str(instrument_id), provider, start, end, as_of, as_of))
        rows = cursor.fetchall()
    if not rows:
        raise ValueError("no PAPER history available")
    result = []
    for day, opening, closing, row_currency, quality, published, available, revision in rows:
        if quality not in ("valid", "staged_unverified"):
            raise ValueError(f"PAPER history quality is ineligible: {quality}")
        if quality == "staged_unverified" and not allow_staged_simulation:
            raise ValueError("staged_unverified requires explicit PAPER simulation opt-in")
        if (row_currency != currency or type(day) is not date or not start <= day <= end
                or not isinstance(published, datetime) or published.utcoffset() is None
                or not isinstance(available, datetime) or available.utcoffset() is None
                or not published <= available <= as_of or day > published.date()
                or day not in session_closes or published < session_closes[day]
                or type(revision) is not int or revision < 0
                or isinstance(opening, bool) or isinstance(closing, bool)):
            raise ValueError("invalid PAPER history provenance or calendar session")
        try:
            prices = (Decimal(str(opening)), Decimal(str(closing)))
        except (ValueError, TypeError, ArithmeticError) as exc:
            raise ValueError("invalid PAPER history price") from exc
        if any(not price.is_finite() or price <= 0 for price in prices):
            raise ValueError("invalid PAPER history price")
        result.append({
            "day": day, "open": prices[0], "close": prices[1],
            "currency": row_currency, "quality_status": quality,
            "published_at": published, "first_available_at": available,
            "revision": revision,
        })
    return tuple(result)
