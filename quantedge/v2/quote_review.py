"""Non-bookable comparison for invalid candles. Never synthesize OHLCV."""
from decimal import Decimal
from .admission import validate
from .benchmark import FIELDS,Table,close_match


def differences(left, right):
    result=[]
    for field in FIELDS:
        a,b = Decimal(str(left[field])),Decimal(str(right[field]))
        if not (a.is_finite() and b.is_finite()):
            raise ValueError("nonfinite input")
        if abs(a-b) >= (Decimal("0.00001") if field!="volume" else 1):
            result.append(field)
    return result


def compare(primary, daily, html, calendar):
    if len(calendar)!=5 or sorted(set(calendar))!=calendar:
        raise ValueError("expected five distinct sessions")
    table=Table()
    table.feed(html)
    if not set(calendar)<=set(table.rows) or max(table.rows)!=calendar[-1]:
        raise ValueError("secondary coverage")
    try:
        validate(daily)
    except ValueError:
        pass
    else:
        raise ValueError("expected invalid candle")
    anchors=[]
    for day in calendar[:-1]:
        if day in primary and close_match(primary[day],table.rows[day]):
            anchors.append(day)
    target=table.rows[calendar[-1]]
    validate(target)
    return dict(anchors=anchors, candidate=target,
                disagreement=differences(daily,target),day=calendar[-1],
                identity_approved=False,execution_authorized=False,
                status="CONFLICT", substituted=False)
