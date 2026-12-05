"""Research-only momentum strategy and performance reporting."""
from math import sqrt, isfinite
from statistics import mean, stdev
from .factors import Observation, momentum_score
from .mkd_backtest import run_mkd_backtests

def momentum_signal(history, day):
    if len(history) < 253:
        return None
    score = momentum_score([Observation(b.day.isoformat(), b.close) for b in history], day.isoformat())
    return score["momentum_12_1"] > 0

def performance(result, initial_cash):
    if not isfinite(initial_cash) or initial_cash <= 0:
        raise ValueError("invalid initial cash")
    values = [initial_cash] + [s.equity for s in result.snapshots]
    return _performance_values(values, len(result.trades))

def _performance_values(values, trade_count):
    if any(not isfinite(v) or v <= 0 for v in values):
        raise ValueError("invalid equity series")
    peak, drawdown = values[0], 0.0
    for value in values:
        peak = max(peak, value)
        drawdown = max(drawdown, 1 - value / peak)
    returns = [b / a - 1 for a, b in zip(values, values[1:])]
    volatility = stdev(returns) if len(returns) > 1 else 0
    return {"total_return": values[-1] / values[0] - 1,
            "max_drawdown": drawdown,
            "sharpe_zero_rf_252": sqrt(252) * mean(returns) / volatility if volatility else None,
            "trade_count": trade_count, "paper_eligible": False}

def run_momentum(connection, **kwargs):
    if kwargs.get('currency') not in ('EUR', 'USD'):
        raise ValueError('only EUR and USD are supported')
    if "sessions" in kwargs:
        kwargs["sessions"] = tuple(kwargs["sessions"])
    result, benchmark = run_mkd_backtests(
        connection, signals=(momentum_signal, lambda *_: True), **kwargs)
    cash = kwargs.get("initial_cash", 500.0)
    metrics = performance(result, cash)
    # Benchmark uses identical qualified session prices and execution rules.
    baseline = performance(benchmark, cash)
    metrics["benchmark"] = baseline
    metrics["excess_return"] = metrics["total_return"] - baseline["total_return"]
    return result, metrics
