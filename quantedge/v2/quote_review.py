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


def explain_export(yahoo, exchange):
    """Diagnose the existing flags without clearing a single discrepancy.

    A binary32 image proves numerical compatibility only. Multiple exchange
    values can have the same image. Never infer the original trade from it.
    """
    from struct import pack, unpack

    flagged = differences(yahoo, exchange)
    encoding = []
    for field in flagged:
        if field == "volume":
            continue
        value = Decimal(str(exchange[field]))
        # Require an exact binary32 observation and prove the nearest image
        # against both adjacent midpoints. Leave ties for manual review.
        observed = yahoo[field]
        if type(observed) is not float or not 0 < observed < 3.4028234663852886e38:
            continue
        bits = unpack(">I", pack(">f", observed))[0]
        if not bits or bits >= 0x7f7fffff:
            continue
        def exact(index):
            return Decimal.from_float(unpack(">f", pack(">I", index))[0])
        center = exact(bits)
        if center != Decimal.from_float(observed):
            continue
        from fractions import Fraction
        delta = 2 * (Fraction(value) - Fraction(center))
        if Fraction(exact(bits-1)) - Fraction(center) < delta < Fraction(exact(bits+1)) - Fraction(center):
            encoding.append(field)
    return dict(flagged=flagged, binary32_compatible=encoding,
                unexplained=[f for f in flagged if f not in encoding],
                qualified=False, execution_authorized=False)
