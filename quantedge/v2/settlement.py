"""Private per-event settlement review. No bank or broker connection or postings."""
from hashlib import sha256
from datetime import date
from decimal import Decimal
from fractions import Fraction
import re
from .admission import clock
from .custody import fingerprint
from .signed_review import verified_lookup


def positive(value):
    if not isinstance(value,str) or not re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,12})?",value):
        raise ValueError("fixed decimal required")
    x = Fraction(Decimal(value))
    if x <= 0:
        raise ValueError("nonpositive")
    return x


def claim(row):
    t = row["terms"]
    if (t["currency"] != "USD" or t["kind"] not in ("dividend","capital_repayment")
            or not t["instrument_id"] or not t["source"].startswith("https://")
            or any(row[k] is not False for k in ("adjustment_authorized","paper_eligible","payment_fx_verified"))):
        raise ValueError("unexpected issuer terms")
    date.fromisoformat(row["day"])
    for k in ("amount","old_shares","new_shares"):
        positive(t[k])
    return fingerprint(dict(scope="QuantEdge.distribution.v1", terms=t, day=row["day"],
                            symbol=row["symbol"],mic=row["mic"]))


def review(rows, decision, *, lookup, receipts, statements):
    seen, used, out = set(),set(),[]
    for row in rows:
        key = claim(row)
        t = row["terms"]
        identity = t["instrument_id"],row["day"]
        if identity in seen:
            raise ValueError("ambiguous event")
        seen.add(identity)
        grant = lookup(key)
        result = dict(key=key,id=identity[0],day=identity[1],kind=t["kind"],symbol=row["symbol"],
                      payment_fx_verified=False,adjustment_authorized=False,paper_eligible=False)
        out.append(result)
        if grant is None:
            result["reason"]="NO_SIGNED_SETTLEMENT"
            continue
        if (grant["approved"] is not True or grant["revoked"] is not False or grant["key"]!=key
                or not clock(grant["approved_at"]) <= clock(decision) < clock(grant["expires_at"])):
            raise ValueError("invalid review")
        doc = receipts[key]
        if (grant["settlement_sha256"]!=fingerprint(doc) or doc["key"]!=key
                or doc["type"]!="custodian_settlement" or doc["basis"]!="per_old_share"
                or doc["source_currency"]!="USD" or doc["settled_currency"]!="EUR"
                or doc["kind"]!=t["kind"] or doc["instrument_id"]!=identity[0]
                or doc["ex_day"]!=identity[1] or doc["disputed"] is not False
                or not re.fullmatch("[0-9a-f]{64}",doc["statement_sha256"])
                or not doc["line_id"].strip()):
            raise ValueError("wrong settlement scope")
        raw = statements[doc["statement_sha256"]]
        if not raw or sha256(raw).hexdigest()!=doc["statement_sha256"]:
            raise ValueError("statement missing or changed")
        line = doc["statement_sha256"],doc["line_id"]
        if line in used:
            raise ValueError("reused evidence")
        used.add(line)
        credited=clock(doc["credited_at"])
        if (not date.fromisoformat(row["day"])<=date.fromisoformat(doc["payment_day"])<=credited.date()
                or not clock(doc["fixed_at"])<=credited<=clock(doc["received_at"])<=clock(grant["approved_at"])):
            raise ValueError("invalid chronology")
        if positive(doc["usd_per_old_share"])!=positive(t["amount"]):
            raise ValueError("issuer amount")
        gross = positive(doc["eur_per_old_share"])
        if positive(t["amount"])*positive(doc["contract_eur_per_usd"])!=gross:
            raise ValueError("conversion or rounding unresolved")
        result.update(payment_fx_verified=True,document=grant["settlement_sha256"])
    return dict(records=out,execution_authorized=False)


def signed(rows, decision, payload, signature, *, operator, receipts, statements):
    lookup=verified_lookup(payload,signature,decision,operator=operator,scope="QuantEdge.settlements.v1")
    return review(rows,decision,lookup=lookup,receipts=receipts,statements=statements)
