"""Conservative next-session PAPER fills using qualified EOD evidence.
Execution is modeled at the close, not at an unobserved intraday price.
"""
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_EVEN
from .fx import eur_rate

def load_fill(connection, intent, *, provider, fx_provider, as_of, fee=0, expected_currency=None):
    signal=datetime.fromisoformat(intent["signal_at"])
    close=datetime.fromisoformat(intent["session_close"])
    session = date.fromisoformat(str(intent["execution_session"]))
    if (not isinstance(as_of, datetime)
            or any(t.utcoffset() is None for t in (signal,close,as_of))
            or as_of > datetime.now(timezone.utc)
            or close.date() != session
            or signal.astimezone(close.tzinfo).date() >= session
            or not signal < close <= as_of):
        raise ValueError("invalid execution chronology")
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT close,currency,quality_status,published_at,first_available_at,revision
            FROM public.eod_bars WHERE instrument_id=%s AND provider=%s
            AND session_date=%s AND published_at<=%s AND first_available_at<=%s
            ORDER BY revision DESC NULLS LAST FETCH FIRST 1 ROW WITH TIES
        """,(intent["instrument_id"],provider,intent["execution_session"],as_of,as_of))
        rows=cursor.fetchmany(2)
    if len(rows) != 1:
        raise ValueError("missing or ambiguous execution quote")
    row=rows[0]
    if row[2]!="valid":
        raise ValueError("qualified execution quote unavailable")
    price,currency,_,published,available,revision=row
    if currency not in ("EUR", "USD") or (expected_currency is not None and currency != expected_currency):
        raise ValueError("execution quote currency mismatch")
    if not close<=published<=available<=as_of:
        raise ValueError("invalid quote provenance")
    raw_price=Decimal(str(price))
    rate=eur_rate(connection,currency,day=close.date(),as_of=close,provider=fx_provider)
    price=(raw_price*rate).quantize(Decimal("0.00000001"),rounding=ROUND_HALF_EVEN)
    if not price.is_finite() or price<=0 or type(revision) is not int or revision < 0:
        raise ValueError("invalid execution price")
    return dict(instrument_id=intent["instrument_id"],quality_status="valid",currency="EUR",
                session=intent["execution_session"],signal_at=signal.isoformat(),
                executed_at=close.isoformat(),available_at=available.isoformat(),
                price=str(price),reference_price=str(price),fee=str(fee),
                provenance={"source":"MarketDataHub","provider":provider,
                            "instrument_id":str(intent["instrument_id"]),
                            "currency":currency,"quality_status":"valid",
                            "session_date":intent["execution_session"],
                            "revision":revision,"published_at":published.isoformat(),
                            "first_available_at":available.isoformat(),
                            "raw_price":str(raw_price),"eur_rate":str(rate),
                            "fx_provider":fx_provider})
