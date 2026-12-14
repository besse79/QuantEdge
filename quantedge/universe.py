"""Compare independently sourced membership manifests against MKD identifiers."""
from datetime import date, datetime
from uuid import UUID

def verify_membership(connection, manifest, *, day, provider):
    if manifest["as_of"]!=day.isoformat() or set(manifest["markets"])!={"SP500","EURONEXT"}:
        raise ValueError("missing dated market membership")
    expected=set()
    with connection.cursor() as c:
        for market, members in manifest["markets"].items():
            if not members or (market=="SP500" and len(members)<500):
                raise ValueError("incomplete membership")
            seen=set()
            for member in members:
                if member["currency"] not in ("EUR","USD"):
                    continue
                key=(member["symbol"],member["mic"])
                if key in seen:
                    raise ValueError("duplicate membership")
                seen.add(key)
                c.execute("""SELECT instrument_id FROM public.instrument_identifiers
                WHERE provider=%s AND symbol=%s AND mic=%s
                AND currency=%s AND valid_from<=%s AND (valid_to IS NULL OR valid_to>%s)""",
                (provider,*key,member['currency'],day,day))
                rows=c.fetchall()
                if len(rows)!=1:
                    raise ValueError("missing or ambiguous identifier: "+str(key))
                resolved = str(UUID(str(rows[0][0])))
                if resolved in expected or any(
                    str(UUID(str(member[field]))) != resolved
                    for field in ("mkd_candidate", "instrument_id") if field in member
                ):
                    raise ValueError("duplicate or changed dated listing")
                expected.add(resolved)
    if not expected:
        raise ValueError('empty EUR/USD universe')
    return expected


def verify_current_membership(connection, manifest, *, as_of, provider, expected_ids):
    """Recheck dated member identities are still active at the signal cutoff."""
    if not hasattr(as_of, "utcoffset") or as_of.utcoffset() is None:
        raise ValueError("timezone-aware current membership cutoff required")
    expected = {str(UUID(str(item))) for item in expected_ids}
    current = {}
    with connection.cursor() as cursor:
        for members in manifest.get("markets", {}).values():
            for member in members:
                if member.get("currency") not in ("EUR", "USD"):
                    continue
                cursor.execute("""
                    SELECT x.instrument_id,x.valid_from,x.valid_to,i.status
                    FROM public.instruments i
                    JOIN public.instrument_identifiers x ON x.instrument_id=i.id
                    WHERE i.asset_type IN ('equity','stock')
                      AND x.provider=%s AND x.symbol=%s AND x.mic=%s
                      AND x.currency=%s
                """, (provider, member["symbol"], member["mic"],
                      member["currency"]))
                rows = cursor.fetchall()
                def active_at(valid_from, valid_to):
                    if isinstance(valid_from, datetime):
                        if valid_from.utcoffset() is None:
                            return False
                        if valid_from > as_of:
                            return False
                    elif isinstance(valid_from, date):
                        if valid_from > as_of.date():
                            return False
                    else:
                        return False
                    if valid_to is None:
                        return True
                    if isinstance(valid_to, datetime):
                        return valid_to.utcoffset() is not None and valid_to > as_of
                    if isinstance(valid_to, date):
                        return valid_to > as_of.date()
                    return False
                active_rows = [row for row in rows if active_at(row[1], row[2])]
                if len(active_rows) != 1:
                    raise ValueError("membership identity is no longer uniquely active")
                instrument, valid_from, valid_to, status = active_rows[0]
                instrument = str(UUID(str(instrument)))
                identity_key = (member["symbol"], member["mic"], member["currency"])
                if (instrument not in expected
                        or instrument in {item["instrument_id"]
                                          for item in current.values()}):
                    raise ValueError("current membership identity differs from approved snapshot")
                # Equality of the aggregate UUID set does not catch two swapped symbols.
                if any(str(UUID(str(member[field]))) != instrument
                       for field in ("mkd_candidate", "instrument_id") if field in member):
                    raise ValueError("approved symbol changed instrument")
                if "as_of" in manifest:
                    day = date.fromisoformat(manifest["as_of"])
                    begin = valid_from.date() if isinstance(valid_from, datetime) else valid_from
                    if begin > day or day > as_of.date():
                        raise ValueError("identifier not continuous from approval")
                if status != "active":
                    raise ValueError("membership identity is not active at the signal cutoff")
                current[identity_key] = {
                    "instrument_id": instrument,
                    "symbol": member["symbol"], "mic": member["mic"],
                    "currency": member["currency"], "provider": provider,
                    "valid_from": valid_from.isoformat(),
                    "valid_to": valid_to.isoformat() if valid_to is not None else None,
                    "instrument_status": status, "valid_at": as_of.isoformat(),
                }
    if not expected or {item["instrument_id"] for item in current.values()} != expected:
        raise ValueError("current active membership differs from approved snapshot")
    return current
