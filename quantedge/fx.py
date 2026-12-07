"""Point-in-time FX conversion using qualified MKD revisions only."""
from decimal import Decimal
from datetime import date, datetime, timedelta

def eur_rate(connection, currency, *, day, as_of, provider, max_age_days=4):
    if (currency not in ("EUR", "USD") or type(day) is not date
            or not isinstance(as_of, datetime) or as_of.utcoffset() is None
            or day > as_of.date() or type(max_age_days) is not int or max_age_days < 0
            or not isinstance(provider, str) or not provider.strip()):
        raise ValueError("unsupported currency or cutoff")
    if currency=="EUR":
        return Decimal(1)
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT effective_date,rate,quality_status,base,quote,published_at,first_available_at
            FROM (
                SELECT effective_date,rate,quality_status,base,quote,published_at,first_available_at,
                       rank() OVER (
                           PARTITION BY effective_date, base, quote
                           ORDER BY revision DESC NULLS LAST
                       ) AS revision_rank
                FROM public.fx_eod
                WHERE ((base='EUR' AND quote=%s) OR (base=%s AND quote='EUR'))
                  AND provider=%s AND effective_date<=%s
                  AND published_at<=%s AND first_available_at<=%s
            ) AS visible_rates
            WHERE revision_rank=1
            ORDER BY effective_date DESC
            FETCH FIRST 1 ROW WITH TIES
        """,(currency,currency,provider,day,as_of,as_of))
        rows=cursor.fetchmany(2)
    if len(rows) != 1:
        raise ValueError("missing or ambiguous qualified FX")
    row=rows[0]
    effective,rate,status,base,quote,published,available=row
    try:
        rate=Decimal(str(rate))
    except (ValueError, TypeError, ArithmeticError) as exc:
        raise ValueError("invalid or stale FX") from exc
    if (type(effective) is not date or not day-timedelta(days=max_age_days) <= effective <= day
            or (base, quote) not in (("EUR", "USD"), ("USD", "EUR"))
            or not isinstance(published, datetime) or published.utcoffset() is None
            or not isinstance(available, datetime) or available.utcoffset() is None
            or published.date() < effective or not published <= available <= as_of
            or status!="valid" or not rate.is_finite() or rate<=0):
        raise ValueError("invalid or stale FX")
    return Decimal(1)/rate if base=="EUR" else rate

def convert_to_eur(amount, rate):
    amount,rate=Decimal(str(amount)),Decimal(str(rate))
    if not amount.is_finite() or not rate.is_finite() or amount<0 or rate<=0:
        raise ValueError("invalid conversion")
    return amount*rate
