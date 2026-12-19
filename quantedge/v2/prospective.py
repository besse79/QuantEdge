"""Issuer corroboration at receipt time. Never an index or trading certificate."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import re
import unicodedata

from .replay import unique

VENUES = {"XNYS": ("NYQ", "USD"), "XPAR": ("PAR", "EUR"),
          "XAMS": ("AMS", "EUR"), "XBRU": ("BRU", "EUR"), "XLIS": ("LIS", "EUR")}


def name(text):
    if not isinstance(text, str):
        return ""
    return re.sub("[^A-Z0-9]", "", unicodedata.normalize("NFKD", text.upper()))


def valid_isin(value):
    if not isinstance(value, str) or not re.fullmatch("[A-Z]{2}[A-Z0-9]{9}[0-9]", value):
        return False
    digits = "".join(str(int(c, 36)) for c in value)
    return sum(sum(map(int, str(int(c) * (1 + i % 2)))) for i, c in enumerate(digits[::-1])) % 10 == 0


def inspect(row, raw, received, session, decision, *, corroborated=None):
    """Corroborate identity separately from close availability. Never fill gaps."""
    result = dict(symbol=row["symbol"], mic=row["mic"], currency=row["currency"],
                  received_at=received.isoformat(), digest=sha256(raw).hexdigest(),
                  historical=False, execution_authorized=False, approved=False)

    def fail(reason):
        return dict(result, reason=reason)

    if received.utcoffset() is None or decision.utcoffset() is None or received > decision:
        return fail("CLOCK")
    venue = VENUES.get(row["mic"])
    if not venue or row["currency"] != venue[1]:
        return fail("SCOPE")
    try:
        chart = json.loads(raw, object_pairs_hook=unique)["chart"]
        if chart["error"] is not None:
            return fail("PROVIDER")
        data, = chart["result"]
        m = data["meta"]
        if (m["symbol"], m["exchangeName"], m["currency"], m["instrumentType"]) != (
                row["symbol"], venue[0], venue[1], "EQUITY"):
            return fail("IDENTITY")
        quotes, = data["indicators"]["quote"]
        times = data["timestamp"]
        prices = quotes["close"]
        if not times or len(times) != len(prices) or times != sorted(set(times)):
            return fail("SERIES")
        close = prices[-1]
        result["close_observed"] = type(close) in (int, float) and math.isfinite(close) and close > 0
        at = datetime.fromtimestamp(times[-1], timezone.utc)
        market = datetime.fromtimestamp(m["regularMarketTime"], timezone.utc)
        if at.date() != session or market.date() != session or not at <= market <= received:
            return fail("SESSION")
        expected = row["issuer"]
        if venue[1] == "USD":
            if not corroborated or any(row.get(k) != corroborated.get(k) for k in ("symbol", "mic", "cik")) or not row.get("cik"):
                return fail("SEC_DIRECTORY")
            expected = corroborated["name"]
        elif not valid_isin(row.get("isin")):
            return fail("ISIN")
        if not name(expected) or name(expected) != name(m.get("longName")):
            suffix = re.sub(r"\s+(?:S\.?A|N\.?V|PLC)\.?$", "", str(m.get("longName") or "").upper())
            if venue[1] == "EUR" and name(expected) and name(expected) == name(suffix):
                return fail("LEGAL_SUFFIX_REVIEW")
            return fail("NAME")
        return dict(result, reason="CORROBORATED", issuer=m["longName"], session=str(session))
    except (ValueError, KeyError, TypeError, IndexError, OverflowError, OSError, AttributeError):
        return fail("MALFORMED")
