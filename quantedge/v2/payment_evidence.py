"""Issuer EUR election terms, distinct from payment confirmations and spot rates."""
from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import html
import json
import re
from xml.etree import ElementTree

from .admission import clock


def shell_election(body, *, url, expected_digest, observed_at, ex_day, usd):
    if (not re.fullmatch(r"https://www\.shell\.com/(?:news-and-insights|investors)/[a-z0-9/-]+\.html", url)
            or hashlib.sha256(body).hexdigest() != expected_digest
            or clock(observed_at) > datetime.now(timezone.utc)):
        raise ValueError("unverified source")
    text = " ".join(html.unescape(json.dumps(json.loads(body), ensure_ascii=False)).split())
    amounts = set(re.findall(r"US\$(0\.\d+), €(0\.\d+) or [\d.]+p per ordinary share", text))
    payments = set(re.findall(r"payable on ([A-Z][a-z]+ \d+, \d{4})", text))
    windows = set(re.findall(r"three dealing days from ([A-Z][a-z]+ \d+) to ([A-Z][a-z]+ \d+, \d{4})", text))
    if len(amounts) != 1 or len(payments) != 1 or len(windows) != 1:
        raise ValueError("ambiguous terms")
    declared, offered = amounts.pop()
    start, end = windows.pop()
    parse = lambda value: datetime.strptime(value, "%B %d, %Y").date()
    fixing = parse(start + end[-6:]), parse(end)
    payment = parse(payments.pop())
    if (Decimal(declared) != Decimal(usd) or Decimal(offered) <= 0
            or not date.fromisoformat(ex_day) < fixing[0] < fixing[1] < payment
            or (payment - date.fromisoformat(ex_day)).days > 70
            or fixing[1] > clock(observed_at).date()):
        raise ValueError("inconsistent amounts or chronology")
    return dict(issuer="Shell plc", source=url, digest=expected_digest, observed_at=observed_at,
                ex_day=ex_day, payable=str(payment), window=list(map(str, fixing)), usd=declared,
                gross_eur=offered, election="EUR", payment_confirmed=False, paper_eligible=False)


def ecb_usd_reference(body, day):
    """No carry-forward, no implicit claim of settlement."""
    date.fromisoformat(day)
    root = ElementTree.fromstring(body)
    rates = [child.attrib["rate"] for node in root.iter() if node.get("time") == day
             for child in node if child.get("currency") == "USD"]
    if len(rates) != 1 or not Decimal(rates[0]).is_finite() or Decimal(rates[0]) <= 0:
        raise ValueError("missing or ambiguous ECB reference")
    return rates[0]
