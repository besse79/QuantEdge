"""Session-by-session MKD research backtest, without a shared future cutoff."""
from dataclasses import dataclass
from datetime import date, datetime, timezone
from math import isfinite
from .backtest import Bar, backtest
from .mkd_history import load_history

@dataclass(frozen=True)
class Session:
    day: date
    opens_at: datetime
    cutoff: datetime
    closes_at: datetime

@dataclass(frozen=True)
class OpeningEvidence:
    """Caller-supplied opening observation; timestamps do not certify its source."""
    price: float
    observed_at: datetime
    available_at: datetime

def run_mkd_backtest(connection, *, instrument_id, provider, currency,
                     history_start, sessions, signal, initial_cash=500.0,
                     fee_per_order=0.0, calendar_name=None, opening_evidence=None,
                     sizing="signal_close"):
    """Use explicit exchange-local session timestamps and a historical signal callback.

    The callback receives only the immutable history visible at that session's
    cutoff. Execution uses the next session's recorded open, retrospectively.
    Missing session data aborts the run; no real orders are placed.
    """
    return run_mkd_backtests(connection, instrument_id=instrument_id, provider=provider,
                             currency=currency, history_start=history_start,
                             sessions=sessions, signals=(signal,), initial_cash=initial_cash,
                             fee_per_order=fee_per_order, calendar_name=calendar_name,
                             opening_evidence=opening_evidence, sizing=sizing)[0]


def run_mkd_backtests(connection, *, instrument_id, provider, currency,
                      history_start, sessions, signals, initial_cash=500.0,
                      fee_per_order=0.0, calendar_name=None, opening_evidence=None,
                      sizing="signal_close"):
    """Simulate strategies against the same immutable per-session history snapshots."""
    signals = tuple(signals)
    if sizing not in ("execution_open", "signal_close"):
        raise ValueError("invalid sizing mode")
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
                session.closes_at.date() != session.day or
                not session.opens_at < session.closes_at <= session.cutoff or
                session.cutoff > now or
                (previous is not None and
                 (previous.day >= session.day or previous.cutoff >= session.opens_at))):
            raise ValueError("invalid session chronology")
        previous = session
    execution_prices = None
    if opening_evidence is not None:
        # Validate the complete manifest before querying history or invoking signals.
        # The first session cannot contain an execution of a signal in this run.
        if set(opening_evidence) != {s.day for s in sessions[1:]}:
            raise ValueError("opening evidence must cover every execution session")
        execution_prices = {}
        for session in sessions[1:]:
            evidence = opening_evidence[session.day]
            if (not isinstance(evidence, OpeningEvidence)
                    or not isinstance(evidence.observed_at, datetime)
                    or not isinstance(evidence.available_at, datetime)
                    or evidence.observed_at.utcoffset() is None
                    or evidence.available_at.utcoffset() is None
                    or evidence.observed_at != session.opens_at
                    or not evidence.observed_at <= evidence.available_at <= session.opens_at
                    or isinstance(evidence.price, bool)):
                raise ValueError("invalid opening evidence")
            try:
                price = float(evidence.price)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError("invalid opening evidence") from exc
            if not isfinite(price) or price <= 0:
                raise ValueError("invalid opening evidence")
            execution_prices[session.day] = price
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
    # Even without an independently verified calendar, the supplied manifest
    # gives close times for replay sessions. Apply them to every revision,
    # including corrections that only become available on a later day.
    known_session_closes = {session.day: session.closes_at for session in sessions}
    replay_days = {session.day for session in sessions}
    for session in sessions:
        history = load_history(connection, instrument_id=instrument_id,
                               provider=provider, currency=currency,
                               start=history_start, end=session.day,
                               as_of=session.cutoff, end_session_close=session.closes_at,
                               session_closes=session_closes,
                               known_session_closes=known_session_closes)
        if not history or history[-1].day != session.day:
            raise ValueError("missing qualified execution session")
        if session_closes is not None:
            expected_days = {day for day in session_closes if day <= session.day}
            if {bar.day for bar in history} != expected_days:
                raise ValueError("incomplete qualified calendar history")
        # A previously omitted session may only become visible several cutoffs
        # later. Check the entire replay interval, not just the latest gap.
        if any(sessions[0].day <= bar.day <= session.day and bar.day not in replay_days
               for bar in history):
            raise ValueError("execution calendar skips a visible session")
        bar = history[-1]
        bars.append(Bar(bar.day, execution_prices[bar.day], bar.close)
                    if execution_prices is not None and bar.day in execution_prices else bar)
        history = tuple(history)
        for signal, strategy_targets in zip(signals, targets):
            target = signal(history, session.day)
            if target is not None:
                if type(target) is not bool:
                    raise ValueError("signal must be boolean or None")
                strategy_targets[session.day] = target
    return tuple(backtest(bars, strategy_targets, initial_cash=initial_cash,
                          fee_per_order=fee_per_order, sizing=sizing)
                 for strategy_targets in targets)
