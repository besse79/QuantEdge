"""Deterministic point-in-time, long-only multi-asset portfolio replay.

Bars must be sourced from MKD and already converted to EUR using the paired
point-in-time FX fields. The engine never fetches data, certifies data, or trades
at the signal close: each signal is executed at the next shared session open.
"""
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_EVEN
from math import isfinite, sqrt
from statistics import mean, stdev


@dataclass(frozen=True)
class PortfolioBar:
    instrument_id: str
    day: date
    open: float
    close: float
    open_at: datetime
    close_at: datetime
    currency: str
    fx_eur_rate: float
    fx_source: str
    fx_quality_status: str
    fx_revision: int
    fx_session_date: date
    fx_published_at: datetime
    fx_first_available_at: datetime
    source: str
    quality_status: str
    revision: int
    published_at: datetime
    first_available_at: datetime
    session_complete: bool
    calendar: str


@dataclass(frozen=True)
class SignalSnapshot:
    day: date
    published_at: datetime
    scores: dict[str, float]


@dataclass(frozen=True)
class PortfolioTrade:
    day: date
    executed_at: datetime
    instrument_id: str
    side: str
    quantity: int | Decimal
    reference_price_eur: float
    price_eur: float
    fee_eur: float
    slippage_eur: float
    signal_day: date


@dataclass(frozen=True)
class PortfolioSnapshot:
    day: date
    cash_eur: float
    equity_eur: float
    positions: dict[str, int | Decimal]
    exposure_eur: float
    quality_statuses: tuple[str, ...]


def run_portfolio_backtest(bars_by_instrument, signals, *, as_of,
                           initial_cash=500, max_positions=5,
                           max_position_weight=0.20, fee_per_order=0,
                           slippage_bps=0, allow_staged_simulation=False,
                           benchmark_eur=None, fractional=False):
    """Replay ranked positive scores with optional fractional shares and no look-ahead.

    The caller supplies scanner snapshots and calendar-complete MKD daily bars.
    Missing sessions fail closed. USD bars must include a point-in-time EUR rate;
    costs are fixed per order and slippage is applied adversely in basis points.
    ``staged_unverified`` is accepted only with the explicit simulation flag and
    remains marked as staged in every output. ``legacy_unverified`` is rejected.
    """
    if not isinstance(as_of, datetime) or as_of.utcoffset() is None:
        raise ValueError("aware backtest cutoff required")
    cash0, fee, weight = Decimal(str(initial_cash)), Decimal(str(fee_per_order)), Decimal(str(max_position_weight))
    if (not cash0.is_finite() or cash0 <= 0 or not fee.is_finite() or fee < 0
            or not weight.is_finite() or not 0 < weight <= 1
            or type(max_positions) is not int or max_positions < 1
            or type(slippage_bps) is not int or not 0 <= slippage_bps < 10000
            or max_positions * weight > 1):
        raise ValueError("invalid portfolio risk or cost parameters")
    if not isinstance(bars_by_instrument, dict) or not bars_by_instrument:
        raise ValueError("portfolio bars required")
    checked = {}
    dates = None
    calendars = set()
    for instrument, rows in bars_by_instrument.items():
        if not instrument or not rows:
            raise ValueError("empty instrument history")
        rows = tuple(rows)
        days = tuple(r.day for r in rows)
        if days != tuple(sorted(set(days))) or any(r.instrument_id != instrument for r in rows):
            raise ValueError("duplicate, unsorted, or mismatched instrument history")
        if dates is None:
            dates = days
        elif days != dates:
            raise ValueError("incomplete shared-session portfolio history")
        for row in rows:
            timestamps = (row.open_at, row.close_at, row.published_at, row.first_available_at)
            if (type(row.day) is not date or any(not isinstance(t, datetime) or t.utcoffset() is None for t in timestamps)
                    or row.open_at.date() != row.day or row.close_at.date() != row.day
                    or row.open_at >= row.close_at or row.source != "MarketDataHub"
                    or row.currency not in ("EUR", "USD") or type(row.revision) is not int or row.revision < 0
                    or not row.session_complete or not row.calendar
                    or not row.published_at <= row.first_available_at <= as_of
                    or any(isinstance(p, bool) or not isfinite(p) or p <= 0 for p in (row.open,row.close,row.fx_eur_rate))):
                raise ValueError("invalid bar provenance or price")
            if row.quality_status == "legacy_unverified":
                raise ValueError("legacy_unverified bars are excluded")
            if row.quality_status == "staged_unverified" and not allow_staged_simulation:
                raise ValueError("staged_unverified requires explicit PAPER simulation mode")
            if row.quality_status not in ("valid", "staged_unverified"):
                raise ValueError("unsupported bar quality")
            if row.currency == "EUR" and Decimal(str(row.fx_eur_rate)) != 1:
                raise ValueError("EUR bars must use identity FX")
            if (not isinstance(row.fx_session_date,date) or row.fx_session_date>row.day
                    or type(row.fx_revision) is not int or row.fx_revision<0
                    or any(not isinstance(t,datetime) or t.utcoffset() is None for t in (row.fx_published_at,row.fx_first_available_at))
                    or not row.fx_published_at<=row.fx_first_available_at<=as_of
                    or row.fx_source!="MarketDataHub"
                    or row.fx_quality_status not in ("valid","staged_unverified")
                    or (row.fx_quality_status=="staged_unverified" and not allow_staged_simulation)
                    or (row.currency=="USD" and row.fx_first_available_at>row.open_at)):
                raise ValueError("invalid or unavailable point-in-time FX provenance")
            calendars.add(row.calendar)
        checked[instrument] = rows
    if len(calendars) != 1 or not dates:
        raise ValueError("one common exchange calendar required")
    indexed = {iid: {row.day: row for row in rows} for iid, rows in checked.items()}
    if any(len({(series[day].open_at, series[day].close_at)
                for series in indexed.values()}) != 1 for day in dates):
        raise ValueError("inconsistent exchange session times")
    signal_rows = tuple(signals)
    if any(not isinstance(s, SignalSnapshot) for s in signal_rows):
        raise ValueError("SignalSnapshot inputs required")
    signal_days = tuple(s.day for s in signal_rows)
    if signal_days != tuple(sorted(set(signal_days))) or any(day not in dates[:-1] for day in signal_days):
        raise ValueError("signals must be ordered and have a following session")
    signal_map = {}
    for snap in signal_rows:
        next_day = dates[dates.index(snap.day)+1]
        next_opens = [indexed[iid][next_day].open_at for iid in indexed]
        if (not isinstance(snap.published_at,datetime) or snap.published_at.utcoffset() is None or snap.published_at > as_of
                or snap.published_at < max(indexed[iid][snap.day].close_at for iid in indexed)
                or snap.published_at >= min(next_opens)):
            raise ValueError("signal snapshot is not available between close and next open")
        if set(snap.scores)-set(indexed) or any(isinstance(v,bool) or not isinstance(v,(int,float)) or not isfinite(v) for v in snap.scores.values()):
            raise ValueError("invalid cross-sectional signal scores")
        if any(indexed[iid][snap.day].first_available_at>snap.published_at
               or indexed[iid][snap.day].published_at>snap.published_at for iid in indexed):
            raise ValueError("signal uses bars unavailable at its information cutoff")
        signal_map[snap.day] = snap

    def eur(value, row):
        return (Decimal(str(value))*Decimal(str(row.fx_eur_rate))).quantize(Decimal("0.00000001"))

    if type(fractional) is not bool:
        raise ValueError("fractional must be boolean")
    cash, holdings, entry_cost = cash0, {}, {}
    realized = []
    opened, holding_days = {}, []
    blocked = {"capacity": 0, "funding": 0, "opening_cap": 0, "size": 0}
    trades, snapshots = [], []
    active_targets = ()
    latest_signal_day = None
    for index, day in enumerate(dates):
        if index:
            previous = dates[index-1]
            snap = signal_map.get(previous)
            if snap is not None:
                latest_signal_day = previous
                active_targets = tuple(iid for iid, score in sorted(snap.scores.items(), key=lambda kv:(-kv[1],kv[0]))
                                        if score > 0)[:max_positions]
                # Sizing is fixed from the previous close, before next-open prices
                # or proceeds are known.
                signal_equity=Decimal(str(snapshots[-1].equity_eur))
                # No opening sale can release funds or a slot for the same basket.
                funds = cash
                slots = max_positions - len(holdings)
                opening_equity = cash + sum(
                    qty * eur(indexed[iid][day].open, indexed[iid][day])
                    for iid, qty in holdings.items()
                )
                for iid in sorted(set(holdings)-set(active_targets)):
                    row=indexed[iid][day]
                    reference=eur(row.open,row)
                    fill=(reference*(Decimal(1)-Decimal(slippage_bps)/10000)).quantize(Decimal("0.00000001"),rounding=ROUND_HALF_EVEN)
                    qty=holdings.pop(iid)
                    if cash + fill*qty < fee:
                        raise ValueError("unfunded sale")
                    if fill <= 0:
                        raise ValueError("invalid sale fill")
                    opening_equity -= (reference-fill)*qty + fee
                    funds = max(Decimal(0), funds - max(Decimal(0), fee-fill*qty))
                    holding_days.append((day-opened.pop(iid)).days)
                    cash += fill*qty-fee
                    realized.append(fill*qty-fee-entry_cost.pop(iid)*qty)
                    trades.append(PortfolioTrade(day,row.open_at,iid,"SELL",qty,float(reference),float(fill),float(fee),float((reference-fill)*qty),previous))
                for iid in active_targets:
                    if iid in holdings:
                        continue
                    signal_close=eur(indexed[iid][previous].close,indexed[iid][previous])
                    slip_factor = Decimal(1) + Decimal(slippage_bps)/10000
                    expected = (signal_close*slip_factor).quantize(
                        Decimal("0.00000001"), rounding=ROUND_HALF_EVEN)
                    if expected <= 0:
                        raise ValueError("invalid signal price")
                    units = (signal_equity*weight-fee)/expected
                    quantity = (units.quantize(Decimal("0.000001"), rounding=ROUND_FLOOR)
                                if fractional else int(units.to_integral_value(rounding=ROUND_FLOOR)))
                    row=indexed[iid][day]
                    reference=eur(row.open,row)
                    fill=(reference*(Decimal(1)+Decimal(slippage_bps)/10000)).quantize(Decimal("0.00000001"),rounding=ROUND_HALF_EVEN)
                    if fill <= 0:
                        raise ValueError("invalid purchase fill")
                    cost = quantity*fill + fee
                    if quantity <= 0:
                        blocked["size"] += 1
                        continue
                    if slots <= 0:
                        blocked["capacity"] += 1
                        continue
                    if cost > min(signal_equity, opening_equity)*weight:
                        blocked["opening_cap"] += 1
                        continue
                    if cost > min(funds, cash):
                        blocked["funding"] += 1
                        continue
                    cash -= cost
                    funds -= cost
                    slots -= 1
                    opening_equity -= (fill-reference)*quantity + fee
                    opened[iid] = day
                    holdings[iid]=quantity
                    entry_cost[iid]=fill+fee/quantity
                    trades.append(PortfolioTrade(day,row.open_at,iid,"BUY",quantity,float(reference),float(fill),float(fee),float((fill-reference)*quantity),previous))
        position_values={iid:eur(indexed[iid][day].close,indexed[iid][day])*qty for iid,qty in holdings.items()}
        exposure=sum(position_values.values(),Decimal(0))
        equity=cash+exposure
        if equity <= 0 or not equity.is_finite():
            raise ValueError("invalid portfolio equity")
        qualities=tuple(sorted({q for iid in indexed for q in
                                (indexed[iid][day].quality_status,indexed[iid][day].fx_quality_status)}))
        snapshots.append(PortfolioSnapshot(day,float(cash),float(equity),dict(holdings),float(exposure),qualities))

    values=[float(cash0)]+[s.equity_eur for s in snapshots]
    returns=[b/a-1 for a,b in zip(values,values[1:])]
    peak=values[0]; max_dd=0.0
    for value in values:
        peak=max(peak,value); max_dd=max(max_dd,1-value/peak)
    gross_wins=sum(value for value in realized if value>0)
    gross_losses=-sum(value for value in realized if value<0)
    metrics={"initial_capital_eur":float(cash0),"final_equity_eur":values[-1],
             "total_return":values[-1]/values[0]-1,"annualized_return":(values[-1]/values[0])**(252/max(1,len(snapshots)))-1,
             "max_drawdown":max_dd,"sharpe_zero_rf_252":sqrt(252)*mean(returns)/stdev(returns) if len(returns)>1 and stdev(returns)>0 else None,
             "sortino_zero_rf_252":sqrt(252)*mean(returns)/sqrt(mean([min(r,0)**2 for r in returns])) if returns and mean([min(r,0)**2 for r in returns])>0 else None,
             "profit_factor":gross_wins/gross_losses if gross_losses else None,"trade_count":len(trades),
             "win_rate":sum(value>0 for value in realized)/len(realized) if realized else None,
             "average_exposure_eur":mean(s.exposure_eur for s in snapshots),
             "quality_statuses":sorted({q for s in snapshots for q in s.quality_statuses}),
             "paper_eligible":False,"live_execution_authorized":False}
    traded = sum(float(t.quantity)*t.reference_price_eur for t in trades)
    fees = sum(t.fee_eur for t in trades)
    friction = sum(t.slippage_eur for t in trades)
    metrics.update(
        blocked_entries=blocked, fees_eur=fees, slippage_eur=friction,
        gross_return_same_fills=metrics["total_return"]+(fees+friction)/float(cash0),
        turnover=traded/float(cash0), average_order_eur=traded/len(trades) if trades else None,
        average_exposure=mean(s.exposure_eur/s.equity_eur for s in snapshots),
        average_holding_days=mean(holding_days) if holding_days else None,
        closed_positions=len(holding_days),
    )
    if benchmark_eur is not None:
        if not isinstance(benchmark_eur,dict) or set(benchmark_eur)!=set(dates):
            raise ValueError("benchmark must cover the exact shared session set")
        benchmark_values=[]
        for day in dates:
            row=benchmark_eur[day]
            if (not isinstance(row,PortfolioBar) or row.day!=day or row.source!="MarketDataHub"
                    or not row.session_complete or row.quality_status not in ("valid","staged_unverified")
                    or (row.quality_status=="staged_unverified" and not allow_staged_simulation)
                    or row.currency not in ("EUR","USD") or row.fx_source!="MarketDataHub"
                    or row.fx_quality_status not in ("valid","staged_unverified")
                    or (row.fx_quality_status=="staged_unverified" and not allow_staged_simulation)
                    or row.first_available_at>as_of or row.fx_first_available_at>as_of):
                raise ValueError("benchmark lacks eligible MKD provenance")
            benchmark_values.append(eur(row.close,row))
        if any(not v.is_finite() or v<=0 for v in benchmark_values):
            raise ValueError("invalid benchmark series")
        metrics["benchmark_return"] = float(benchmark_values[-1]/benchmark_values[0]-1)
        metrics["excess_return"] = metrics["total_return"]-metrics["benchmark_return"]
    return {"trades":tuple(trades),"snapshots":tuple(snapshots),"metrics":metrics,
            "data_warning":"staged_unverified — PAPER simulation only; not certified" if any("staged_unverified" in s.quality_statuses for s in snapshots) else None,
            "signal_count":len(signal_rows),"source":"MarketDataHub"}
