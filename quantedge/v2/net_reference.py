"""Retrospective EUR buy-and-hold comparator. No production execution routes."""
from decimal import Decimal as D, ROUND_DOWN
from datetime import date
from quantedge.calendar import exchange_sessions
from quantedge.economics import tariff


def amount(value, zero=False):
    v=D(str(value))
    if not v.is_finite() or v<0 or (v==0 and not zero):
        raise ValueError("invalid reference amount")
    return v


def net_reference(currency, days, prices, distributions, rates, *, fraction, tariff_name, bps, lag):
    """Fixed EUR budget at a subsequent opening. Non-reinvested accruals, final close mark."""
    venue,symbol={"EUR":("XETR","EXSA"),"USD":("ARCX","SPY")}[currency]
    if (type(lag) is not int or not 1<=lag<len(days) or type(fraction) is not bool
            or type(bps) is not int or not 0<=bps<9900):
        raise ValueError("invalid simulation parameters")
    calendar=exchange_sessions(venue,date.fromisoformat(days[0]),date.fromisoformat(days[-1]))
    if (list(days)!=[str(s.day) for s in calendar] or not set(distributions)<=set(days)
            or set(rates)!=set(days) or not set(days)<=set(prices)):
        raise ValueError("incomplete or inconsistent calendar")
    row={}
    for d in days:
        if currency=="EUR":
            if rates[d]!=(d,D(1)):
                raise ValueError("unexpected domestic conversion")
        else:
            fixing=date.fromisoformat(rates[d][0])
            if not 0<(date.fromisoformat(d)-fixing).days<=5:
                raise ValueError("stale or same-day rate")
        fx=amount(rates[d][1])
        opened,closed=prices[d]
        row[d]=(amount(opened)*fx,amount(closed)*fx,amount(distributions.get(d,0),zero=True)*fx)
    reference=(row[days[-1]][1]+sum(row[d][2] for d in days[1:]))/row[days[0]][1]-1
    fee=tariff(currency,tariff_name)
    rate=fee.rate+D(bps)/10000
    cost=row[days[lag]][0]
    units=((D(500)-fee.fixed)/(cost*(1+rate))).quantize(D("0.000001") if fraction else D(1),
                                                      rounding=ROUND_DOWN)
    spent=units*cost
    charges=fee.fixed+spent*rate if units else D(0)
    cash=D(500)-spent-charges
    peak=D(500)
    dd=income=D(0)
    for d in days[lag:]:
        if d>days[lag]:
            income+=units*row[d][2]
        equity=cash+income+units*row[d][1]
        peak=max(peak,equity)
        dd=max(dd,1-equity/peak)
    if cash<0 or abs(equity-500-income+charges-units*(row[days[-1]][1]-cost))>=D("1e-18"):
        raise ValueError("budget or attribution")
    return dict(symbol=symbol,venue=venue,lag=lag,first=days[lag],last=days[-1],fraction=fraction,
                tariff=tariff_name,bps=bps,gross_reference=float(reference),units=str(units),
                fees=float(charges),net=float(equity/500-1) if units else None,dd=float(dd) if units else None,
                traded=bool(units),execution_authorized=False)
