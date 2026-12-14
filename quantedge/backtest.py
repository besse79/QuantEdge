"""Deterministic, long-only, point-in-time daily PAPER backtest.

A signal dated t is executed at the next available bar's open (t+1).
Only signals with a timestamp strictly earlier than the execution bar may trade.
Prices and signals must be sorted, unique, finite, and positive where applicable.
No network, database access, or real orders.
"""
from dataclasses import dataclass
from datetime import date
from math import isfinite
from fractions import Fraction
from typing import Mapping, Sequence


@dataclass(frozen=True)
class Bar:
    day: date
    open: float
    close: float


@dataclass(frozen=True)
class Trade:
    day: date
    side: str
    quantity: int | Fraction
    price: float
    fee: float


@dataclass(frozen=True)
class Snapshot:
    day: date
    cash: float
    quantity: int | Fraction
    equity: float


@dataclass(frozen=True)
class ExecutionDecision:
    signal_day: date
    execution_day: date
    target: bool
    outcome: str
    requested_quantity: int | Fraction
    sizing_price: float | None
    execution_price: float


@dataclass(frozen=True)
class BacktestResult:
    trades: tuple[Trade, ...]
    snapshots: tuple[Snapshot, ...]
    execution_decisions: tuple[ExecutionDecision, ...] = ()


def backtest(
    bars: Sequence[Bar],
    signals: Mapping[date, bool],
    *,
    initial_cash: float = 500.0,
    fee_per_order: float = 0.0,
    sizing: str = "signal_close", fractional: bool = False,
) -> BacktestResult:
    """Run one-instrument all-in PAPER simulation with next-open execution.

    Signals are boolean target exposures, observed only after their day's close.
    Missing signal means retain the current exposure. Fractional shares are not
    supported. With signal_close sizing, quantity is fixed using the signal
    day's close and an unaffordable order is skipped at the next open.
    """
    if isinstance(initial_cash, bool) or not isfinite(initial_cash) or initial_cash <= 0:
        raise ValueError("initial_cash must be finite and positive")
    if isinstance(fee_per_order, bool) or not isfinite(fee_per_order) or fee_per_order < 0:
        raise ValueError("fee_per_order must be finite and nonnegative")
    days = [bar.day for bar in bars]
    if any(type(day) is not date for day in days):
        raise ValueError("bars must use calendar dates")
    if days != sorted(set(days)):
        raise ValueError("bars must have strictly increasing unique dates")
    for bar in bars:
        if any(isinstance(p, bool) or not isfinite(p) or p <= 0 for p in (bar.open, bar.close)):
            raise ValueError("OHLC prices must be finite and positive")
    if any(type(day) is not date or not isinstance(value, bool) for day, value in signals.items()):
        raise ValueError("signals must map dates to booleans")
    if sizing not in ("execution_open", "signal_close"):
        raise ValueError("invalid sizing mode")
    closes = {bar.day: bar.close for bar in bars}
    if sizing == "signal_close" and any(day not in closes for day in signals):
        raise ValueError("signal-close sizing requires a bar for every signal")
    # Account for quoted decimal values exactly until constructing the report.
    if type(fractional) is not bool:
        raise ValueError("fractional must be boolean")
    cash, fee, quantity = Fraction(str(initial_cash)), Fraction(str(fee_per_order)), 0
    trades: list[Trade] = []
    snapshots: list[Snapshot] = []
    decisions: list[ExecutionDecision] = []
    pending = iter(sorted(signals.items()))
    next_signal = next(pending, None)
    for bar in bars:
        # Consume only signals published before this opening, including gaps.
        target = None
        signal_day = None
        while next_signal is not None and next_signal[0] < bar.day:
            signal_day, target = next_signal
            next_signal = next(pending, None)
        if target is not None:
            outcome, requested, sizing_price = "already_at_target", 0, None
            if target and quantity == 0:
                sizing_price = closes[signal_day] if sizing == "signal_close" else bar.open
                scale = 1000000 if fractional else 1
                amount = max(0, ((cash - fee)*scale) // Fraction(str(sizing_price)))
                if fractional: amount = Fraction(amount,scale)
                try:
                    if not isfinite(float(amount)):
                        raise ValueError("nonfinite position quantity")
                except OverflowError as exc:
                    raise ValueError("nonfinite position quantity") from exc
                requested = amount
                outcome = "insufficient_sizing_cash" if not amount else "unaffordable_at_open"
                opening = Fraction(str(bar.open))
                if amount and amount * opening + fee <= cash:
                    cost = amount * opening + fee
                    cash -= cost
                    quantity = amount
                    trades.append(Trade(bar.day, "BUY", amount, bar.open, fee_per_order))
                    outcome = "filled"
            elif not target and quantity:
                requested = quantity
                proceeds = quantity * Fraction(str(bar.open))
                if cash + proceeds < fee:
                    raise ValueError("insufficient cash to cover exit fee")
                cash += proceeds - fee
                trades.append(Trade(bar.day, "SELL", quantity, bar.open, fee_per_order))
                quantity = 0
                outcome = "filled"
            decisions.append(ExecutionDecision(signal_day, bar.day, target, outcome,
                                               requested, sizing_price, bar.open))
        equity = cash + quantity * Fraction(str(bar.close))
        try:
            cash_value, equity_value = float(cash), float(equity)
        except OverflowError as exc:
            raise ValueError("nonfinite portfolio valuation") from exc
        if not isfinite(cash_value) or not isfinite(equity_value):
            raise ValueError("nonfinite portfolio valuation")
        snapshots.append(Snapshot(bar.day, cash_value, quantity, equity_value))
    return BacktestResult(tuple(trades), tuple(snapshots), tuple(decisions))
