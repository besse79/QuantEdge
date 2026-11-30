"""Session-by-session MKD research backtest, without a shared future cutoff."""
from dataclasses import dataclass
from datetime import date, datetime, timezone
from .backtest import backtest
from .mkd_history import load_history

@dataclass(frozen=True)
class Session:
    day: date
    opens_at: datetime
    cutoff: datetime
    closes_at: datetime

def run_mkd_backtest(connection, *, instrument_id, provider, currency,
                     history_start, sessions, signal, initial_cash=500.0,
                     fee_per_order=0.0, calendar_name=None):
    """Use explicit exchange-local session timestamps and a historical signal callback.

    The callback receives only the immutable history visible at that session's
    cutoff. Execution uses the next session's recorded open, retrospectively.
    Missing session data aborts the run; no real orders are placed.
    """
    return run_mkd_backtests(connection, instrument_id=instrument_id, provider=provider,
                             currency=currency, history_start=history_start,
                             sessions=sessions, signals=(signal,), initial_cash=initial_cash,
                             fee_per_order=fee_per_order, calendar_name=calendar_name)[0]


def run_mkd_backtests(connection, *, instrument_id, provider, currency,
                      history_start, sessions, signals, initial_cash=500.0,
                      fee_per_order=0.0, calendar_name=None):
    """Simulate strategies against the same immutable per-session history snapshots."""
    signals = tuple(signals)
    if not signals or any(not callable(signal) for signal in signals):
        raise ValueError("signal callbacks required")
    if currency not in ('EUR', 'USD'):
        raise ValueError('unsupported currency')
    sessions = tuple(sessions)
    if not sessions:
        raise ValueError("sessions required")
    if type(history_start) is not date or history_start > sessions[0].day:
        raise ValueError("invalid history start")
    previous = None
    now = datetime.now(timezone.utc)
    for session in sessions:
        if (type(session.day) is not date or
                any(not isinstance(t, datetime) or t.utcoffset() is None
                    for t in (session.opens_at, session.closes_at, session.cutoff)) or
                session.opens_at.date() != session.day or
                session.cutoff.date() != session.day or
                session.closes_at.date() != session.day or
                not session.opens_at < session.closes_at <= session.cutoff or
                session.cutoff > now or
                (previous is not None and
                 (previous.day >= session.day or previous.cutoff >= session.opens_at))):
            raise ValueError("invalid session chronology")
        previous = session
    session_closes = None
    if calendar_name is not None:
        if not isinstance(calendar_name, str) or not calendar_name.strip():
            raise ValueError("invalid exchange calendar")
        # Import lazily: calendar imports Session from this module.
        from .calendar import exchange_sessions
        calendar = exchange_sessions(calendar_name, history_start, sessions[-1].day)
        session_closes = {session.day: session.closes_at for session in calendar}
        expected = [session for session in calendar if session.day >= sessions[0].day]
        if (len(expected) != len(sessions) or any(
                (actual.day, actual.opens_at, actual.closes_at) !=
                (official.day, official.opens_at, official.closes_at)
                for actual, official in zip(sessions, expected))):
            raise ValueError("session manifest does not match exchange calendar")
    bars, targets = [], [{} for _ in signals]
    previous_day = None
    for session in sessions:
        history = load_history(connection, instrument_id=instrument_id,
                               provider=provider, currency=currency,
                               start=history_start, end=session.day,
                               as_of=session.cutoff, end_session_close=session.closes_at,
                               session_closes=session_closes)
        if not history or history[-1].day != session.day:
            raise ValueError("missing qualified execution session")
        if session_closes is not None:
            expected_days = {day for day in session_closes if day <= session.day}
            if {bar.day for bar in history} != expected_days:
                raise ValueError("incomplete qualified calendar history")
        # Detect omitted sessions present in the history visible at this cutoff.
        if previous_day is not None and any(
                previous_day < bar.day < session.day for bar in history):
            raise ValueError("execution calendar skips a visible session")
        previous_day = session.day
        bars.append(history[-1])
        history = tuple(history)
        for signal, strategy_targets in zip(signals, targets):
            target = signal(history, session.day)
            if target is not None:
                if type(target) is not bool:
                    raise ValueError("signal must be boolean or None")
                strategy_targets[session.day] = target
    return tuple(backtest(bars, strategy_targets, initial_cash=initial_cash,
                          fee_per_order=fee_per_order)
                 for strategy_targets in targets)
