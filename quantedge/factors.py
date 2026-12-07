"""Deterministic, historical-only quantitative factor scoring (no network calls)."""
from dataclasses import dataclass
from math import isfinite, log, sqrt
from statistics import stdev

@dataclass(frozen=True)
class Observation:
    day: str
    close: float


def momentum_score(history: list[Observation], as_of: str) -> dict:
    """12-1 month momentum, using only prices known at as_of.

    Requires at least 253 trading-day observations; last 21 days skipped.
    This is research-only, not a trading authorization.
    """
    rows = sorted((x for x in history if x.day <= as_of), key=lambda x: x.day)
    if len(rows) < 253 or len({x.day for x in rows}) != len(rows):
        raise ValueError('insufficient or duplicate history')
    if any(not isfinite(x.close) or x.close <= 0 for x in rows):
        raise ValueError('invalid close')
    start, end = rows[-253], rows[-22]
    return {'as_of': as_of, 'start_day': start.day, 'end_day': end.day,
            'momentum_12_1': end.close / start.close - 1,
            'paper_eligible': False, 'reason': 'RESEARCH_ONLY_UNVERIFIED_PIT'}


def factor_snapshot(history: list[Observation], as_of: str) -> dict:
    """Return transparent momentum, trend, volatility and drawdown factors.

    Only observations on or before ``as_of`` are used. The result is research
    output and cannot qualify an instrument for PAPER execution.
    """
    rows = sorted((x for x in history if x.day <= as_of), key=lambda x: x.day)
    if len(rows) < 253 or len({x.day for x in rows}) != len(rows):
        raise ValueError('insufficient or duplicate history')
    if any(not isfinite(x.close) or x.close <= 0 for x in rows):
        raise ValueError('invalid close')

    closes = [x.close for x in rows]
    momentum_start, momentum_end = rows[-253], rows[-22]
    sma50 = sum(closes[-50:]) / 50
    sma200 = sum(closes[-200:]) / 200
    returns = [log(b / a) for a, b in zip(closes[-64:-1], closes[-63:])]
    volatility = stdev(returns) * sqrt(252)

    peak = closes[-252]
    max_drawdown = 0.0
    for close in closes[-252:]:
        peak = max(peak, close)
        max_drawdown = min(max_drawdown, close / peak - 1)

    return {
        'as_of': as_of,
        'momentum_12_1': momentum_end.close / momentum_start.close - 1,
        'trend_50_200': sma50 / sma200 - 1,
        'close_above_sma200': closes[-1] > sma200,
        'annualized_volatility_63d': volatility,
        'max_drawdown_252d': max_drawdown,
        'paper_eligible': False,
        'reason': 'RESEARCH_ONLY_UNVERIFIED_PIT',
    }


def rank_factor_snapshots(rows: list[dict]) -> list[dict]:
    """Rank one point-in-time cross section without inventing a composite score.

    Momentum is the primary sort key; trend, lower volatility, lower drawdown,
    and stable instrument ID break ties. Factor values remain visible so that
    strategy weights can be validated out of sample before use.
    """
    seen = set()
    checked = []
    required = ('instrument_id', 'momentum_12_1', 'trend_50_200',
                'annualized_volatility_63d', 'max_drawdown_252d')
    for row in rows:
        if any(key not in row for key in required):
            raise ValueError('missing factor or instrument identifier')
        instrument_id = str(row['instrument_id'])
        if not instrument_id or instrument_id in seen:
            raise ValueError('duplicate or empty instrument identifier')
        seen.add(instrument_id)
        values = [row[key] for key in required[1:]]
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or
               not isfinite(value) for value in values):
            raise ValueError('invalid factor value')
        if row['annualized_volatility_63d'] < 0 or row['max_drawdown_252d'] > 0:
            raise ValueError('factor outside valid range')
        checked.append({**row, 'instrument_id': instrument_id})

    ranked = sorted(checked, key=lambda row: (
        -row['momentum_12_1'], -row['trend_50_200'],
        row['annualized_volatility_63d'], -row['max_drawdown_252d'],
        row['instrument_id']))
    return [{**row, 'rank': index + 1, 'paper_eligible': False,
             'reason': 'RESEARCH_ONLY_UNVERIFIED_PIT'}
            for index, row in enumerate(ranked)]
