"""Non-bookable evidence from normalized SEC excerpts, separate from provider prices."""
from collections import Counter
from datetime import date
from decimal import Decimal
from hashlib import sha256
import re

from .registry import require, stamp

CASH = re.compile(r"(?<![A-Za-z])(?:US\s*)?[$]\s*(?P<usd>[0-9]{0,4}[.][0-9]+|[0-9]{1,4})(?![0-9]|[.][0-9])|(?<![0-9.])(?P<cents>\d{1,3}(?:[.]\d{1,5})?)\s*(?:cents?\b|¢)",re.I)
DECLARATION = re.compile(r"\b(declared|declaration of|approved)\b[^$;]{0,110}?\bdividends?\b",re.I)


def day_pattern(day):
    d=date.fromisoformat(day)
    return re.compile(r'\b(?:(?:'+d.strftime('%B|%b')+r')\.?\s+0?'+str(d.day)+
                      r'(?:st|nd|rd|th)?[,]?\s+'+str(d.year)+r'|0?'+str(d.month)+
                      r'/0?'+str(d.day)+r'/'+str(d.year)+r'|'+day+r')\b',re.I)


# The second sentence must refer directly to the dividend just declared.
# No general cross-sentence date search, vague share class or bare approval.
BOARD = re.compile(
    r"\bboard of (?:directors|trustees) (?:has )?(?:declared|authorized) "
    r"(?:a |an |the )?(?:regular |quarterly |cash |common |annual ){0,4}dividend"
    r"(?: on (?:shares of )?(?:its |the company['’]s )?common stock)? of\s*$", re.I)
SHARES = re.compile(
    r"^\s+per (?:outstanding )?(?:common )?share"
    r"(?: (?:of|on) (?:its |the company['’]s )?(?:outstanding )?common stock)?"
    r"(?:, unchanged from the prior quarter)?"
    r"(?:\. (?:the|such|this) (?:quarterly |cash |common stock ){0,3}dividend "
    r"(?:(?:shall|will) be |is )|, )", re.I)
BLOCK = re.compile(
    r"\b(?:proposed|contingent|subject to|conditional|optional|election|special|"
    r"preferred|if|unless|would|not|may|could|cancelled|canceled|estimated)\b", re.I)


def board_terms(left, tail, rec, pay):
    declaration = BOARD.search(left)
    connection = SHARES.match(tail)
    if not declaration or not connection:
        return False
    if not re.search(r"\bcommon (?:stock|share)\b", declaration.group()+connection.group(), re.I):
        return False
    sentence = tail[connection.end():]
    r, p = rec.search(sentence), pay.search(sentence)
    if not r or not p or r.span() == p.span():
        return False
    end = max(r.end(), p.end())
    body = sentence[:end]
    rest = sentence[end:].lstrip()
    if (rest and not rest.startswith(".") or CASH.search(body)
            or BLOCK.search(body) or re.search(r"[;:]|[.]\s+[A-Z]", body)):
        return False
    if not re.match(r"^(?:paid|payable)\b", body, re.I):
        return False
    record = sentence[:r.start()]
    payment = sentence[:p.start()]
    return bool(re.search(r"\b(?:stockholders|shareholders|holders) of record\b[^0-9]{0,55}$",
                          record, re.I)
                and re.search(r"\b(?:payment date of|paid|payable)(?: on)?\s+$", payment, re.I))


def excerpt(text, amount, record, payment, anchor):
    """Require one amount, separate date labels and common shares in one passage."""
    rec, pay = day_pattern(record), day_pattern(payment)
    require(0 <= anchor < len(text), "offset")
    matches=[]
    for hit in CASH.finditer(text,max(0,anchor-75),min(len(text),anchor+75)):
        value=Decimal(hit['usd']) if hit['usd'] else Decimal(hit['cents'])/100
        if value!=Decimal(amount):
            continue
        left=text[max(0,hit.start()-170):hit.start()]
        tail=text[hit.end():hit.end()+365]
        if board_terms(left, tail, rec, pay):
            matches.append(hit.start())
            continue
        if not DECLARATION.search(left) or re.search(r'[.;]\s+[A-Z]',left.split('dividend')[-1]):
            continue
        r,p=rec.search(tail),pay.search(tail)
        if not r or not p or r.span()==p.span():
            continue
        body=tail[:max(r.end(),p.end())]
        if (CASH.search(body) or re.search(r'\b(preferred|special|optional|election)\b',left+body,re.I)
                or re.search(r'[.;]\s+[A-Z]',body)
                or not re.search(r'\bcommon (?:stock|shares?)\b',body,re.I)
                or not re.search(r'\brecord\b[^;:0-9]{0,55}$',tail[:r.start()],re.I)
                or not re.search(r'\bpayable\b[^;:0-9]{0,40}$',tail[:p.start()],re.I)):
            continue
        matches.append(hit.start())
    return matches[0] if len(matches)==1 else None


def corroborate(event, member, doc, meta, text, cutoff):
    require(event["instrument"]==member["id"] and event["symbol"]==member["symbol"]
            and event["currency"]==member["currency"]=="USD"
            and int(member["issuer_id"])==int(doc["cik"]), "issuer mismatch")
    require(all(meta[k]==doc[k] for k in ("source","cik","accession","sha256",
                "edgar_accepted_at","observed_at")), "metadata mismatch")
    accession=doc["accession"]
    require(re.fullmatch(r'\d{10}-\d{2}-\d{6}',accession)
            and re.fullmatch(r'[0-9a-f]{64}',doc["sha256"])
            and doc["source"].startswith("https://www.sec.gov/Archives/edgar/data/"+
                  str(int(doc["cik"]))+"/"+accession.replace("-","")+"/"), "source")
    accepted, observed=stamp(doc["edgar_accepted_at"]),stamp(doc["observed_at"])
    require(accepted<=observed<=stamp(cutoff) and stamp(event["available_at"])<=stamp(cutoff),
            "chronology")
    ex, amount, record, payment=event["source_terms"]
    require((ex,record,payment)==(event["effective"],event["record"],event["payment"])
            and ex<=record<=payment,"terms")
    offset=doc["offset"] if "offset" in doc else doc["anchors"]["amount"]
    linked=excerpt(text,amount,record,payment,offset)
    return dict(accession=accession,source=doc["source"],source_sha256=doc["sha256"],
                normalized_sha256=sha256(text.encode()).hexdigest(),
                accepted_at=doc["edgar_accepted_at"], observed_at=doc["observed_at"],
                issuer_clause_offset=linked, accepted_before_ex=accepted.date()<date.fromisoformat(ex),
                observed_before_ex=observed.date()<date.fromisoformat(ex))


def describe(event, docs):
    clauses=[x for x in docs if x["issuer_clause_offset"] is not None]
    accessions={x["accession"] for x in clauses}
    return dict(event_id=event["event_id"],instrument=event["instrument"],
        symbol=event["symbol"],effective=event["effective"],resolution=event.get("resolution","RATIO"),
        record=event.get("record"),payment=event.get("payment"),
        announcement=event.get("announcement"),published_at=event.get("published_at"),
        available_at=event["available_at"],documents=docs,clause_count=len(clauses),
        filings=len(accessions),accepted_before_ex=any(x["accepted_before_ex"] for x in clauses),
        observed_before_ex=any(x["observed_before_ex"] for x in clauses),
        cash_credit_permitted=False,adjustment_permitted=False,execution_authorized=False)


def summary(rows):
    counts=Counter()
    for r in rows:
        counts["cases"]+=1
        counts["documents"]+=len(r["documents"])
        counts["with_documents"]+=bool(r["documents"])
        counts["with_clause"]+=bool(r["clause_count"])
        counts["multiple_filings"]+=r["filings"]>1
        counts["accepted_before_ex"]+=r["accepted_before_ex"]
        counts["observed_before_ex"]+=r["observed_before_ex"]
        counts["published"]+=bool(r["published_at"])
        counts["payment_dated"]+=bool(r["payment"])
    return dict(counts)


def verify_partition(events, receipt):
    from .registry import encoded
    versions = sorted([e["event_id"], e["revision"], e["digest"]] for e in events)
    require(len(events) == len({e["event_id"] for e in events}) == receipt["total"]
            and sha256(encoded(versions).encode()).hexdigest() == receipt["revision_sha256"],
            "revision drift")


def compile_review(events, receipt, members, extras, cache):
    """The cache holds normalized text. Its hash is independent of the raw SEC hash."""
    import gzip
    import json
    from .replay import unique
    verify_partition(events, receipt)
    ids = {e["event_id"] for e in events}
    require(set(extras) <= ids, "unknown supplementary event")
    rows = []
    for e in events:
        docs = []
        seen = set()
        for d in e.get("documents", []) + extras.get(e["event_id"], []):
            require(d["sha256"] not in seen, "duplicate document")
            seen.add(d["sha256"])
            (meta, raw), = cache.execute(
                "select meta,body from versions join documents using(sha) where sha=?",
                (d["sha256"],)).fetchall()
            docs.append(corroborate(e, members[e["instrument"]], d,
                        json.loads(meta, object_pairs_hook=unique), gzip.decompress(raw).decode(),
                        receipt["as_of"]))
        rows.append(describe(e, docs))
    return dict(receipt=receipt, rows=rows, summary=summary(rows), certified=False,
                execution_authorized=False)


def report(db, folder, symbol=None):
    from .evidence import latest
    from .registry import visible
    from .history import read
    digest = (folder/"current.sha256").read_text("ascii").strip()
    doc = read(folder, digest)
    receipt = latest(db)
    require(receipt == doc["receipt"] and doc["certified"] is False
            and doc["execution_authorized"] is False, "stale filing archive")
    events = visible(db, receipt["as_of"])
    verify_partition(events, receipt)
    rows = doc["rows"]
    indexed = {r["event_id"]:r for r in rows}
    require(len(indexed) == len(rows) == len(events) and summary(rows) == doc["summary"],
            "coverage mismatch")
    for e in events:
        r = indexed[e["event_id"]]
        for x in r["documents"]:
            accepted, observed = stamp(x["accepted_at"]), stamp(x["observed_at"])
            day = date.fromisoformat(e["effective"])
            require(accepted <= observed <= stamp(receipt["as_of"])
                    and x["accepted_before_ex"] is (accepted.date() < day)
                    and x["observed_before_ex"] is (observed.date() < day), "timeline drift")
        require(r == describe(e, r["documents"]), "inconsistent filing evidence")
    result = dict(archive_sha256=digest, observations_through=receipt["as_of"],
                  summary=doc["summary"], certified=False, execution_authorized=False,
                  cash_credit_permitted=False, adjustment_permitted=False, point_in_time=False)
    if symbol:
        result["matches"] = [r for r in rows if r["symbol"] == symbol]
    return result
