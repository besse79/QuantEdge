"""Diagnostic partition of observations, without authorizing membership or matching on ticker alone."""
import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone


def directory_counts(raw):
    counts = Counter()
    seen = set()
    for item in raw:
        name, isin, _, _, price = item[:5]
        mic = re.search(r"/equities/[A-Z0-9]{12}-([A-Z0-9]{4})", name)
        currency = re.sub("<.*?>", "", price).strip().split()
        if not mic:
            counts["unclassified_product"] += 1
            continue
        key = isin, mic[1]
        if not isin or key in seen:
            raise ValueError("directory identity")
        seen.add(key)
        if mic[1] not in {"XPAR", "XAMS", "XBRU", "XLIS", "MTAA", "XMSM"}:
            counts["outside_selected_venues"] += 1
        elif not currency or not re.fullmatch("[A-Z]{3}", currency[0]):
            counts["currency_unknown"] += 1
        elif currency[0] != "EUR":
            counts["not_eur"] += 1
        else:
            counts["selected"] += 1
    return dict(counts)


def reconcile(document, identifiers, calendars, raw):
    if document["membership_verified"] is not False or document["observed_only"] is not True:
        raise ValueError("observations only")
    ref = datetime.fromisoformat(document["provenance"]["mkd"]["retrieved_utc"])
    if ref.utcoffset() is None:
        raise ValueError("timezone")
    index = defaultdict(list)
    for symbol, currency, mic, asset, status, start, end, uid in identifiers:
        index[symbol].append((currency, mic, asset, status, start, end, uid))
    rows = []
    summary = {}
    seen = set()
    for group, currency in (("SP500", "USD"), ("EURONEXT", "EUR")):
        members = document["markets"][group]
        if not members:
            raise ValueError("empty group")
        isin = Counter(r["isin"] for r in members if r.get("isin"))
        counts = Counter()
        for r in members:
            symbol, mic = r["symbol"], r["mic"]
            key = symbol, mic, currency
            if key in seen or r["currency"] != currency:
                raise ValueError("duplicate or wrong currency")
            seen.add(key)
            ids = index[symbol]
            active = [x for x in ids if x[4] <= ref and (x[5] is None or x[5] > ref)]
            exact = [x for x in active if x[:2] == (currency, mic)]
            if "mkd_candidate" in r:
                if (len(exact) != 1 or str(exact[0][6]) != r["mkd_candidate"]
                        or exact[0][2] not in ("stock", "equity") or exact[0][3] != "active"):
                    raise ValueError("archived match changed")
                counts["matched"] += 1
                continue
            if len(exact) > 1:
                reason = "ambiguous"
            elif exact and exact[0][2] not in ("stock", "equity"):
                reason = "non_equity"
            elif exact:
                reason = "status_or_snapshot_conflict"
            elif active:
                reason = "other_market" if any(x[0] == currency for x in active) else "other_currency"
            elif ids:
                reason = "outside_validity"
            else:
                reason = "no_symbol"
            counts[reason] += 1
            rows.append(dict(group=group, symbol=symbol, mic=mic, currency=currency,
                             reason=reason, issuer=r["issuer"], isin=r.get("isin"), cik=r.get("cik"),
                             cross_listing=isin[r.get("isin")] > 1, calendar=mic in calendars,
                             alternate_mics=sorted({x[1] for x in active}),
                             community_agreement=r.get("wiki") and r.get("dataset"),
                             spy_proxy=r.get("spy_proxy")))
        summary[group] = dict(total=len(members), matched=counts.pop("matched", 0), reasons=dict(counts))
    directory = directory_counts(raw)
    if directory["selected"] != summary["EURONEXT"]["total"]:
        raise ValueError("directory partition")
    return dict(as_of=document["as_of"], membership_verified=False, execution_authorized=False,
                summary=summary, directory=directory, rows=rows,
                missing_by_mic=dict(Counter(r["mic"] for r in rows)),
                no_calendar=sum(not r["calendar"] for r in rows),
                cross_listed_rows=sum(r["cross_listing"] for r in rows))


def read(folder, details):
    digest = (folder/"current.sha256").read_text().strip()
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("digest")
    raw = (folder/(digest+".json")).read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("archive")
    d = json.loads(raw)
    if (d["membership_verified"] is not False or d["execution_authorized"] is not False
            or datetime.fromisoformat(d["checked_at"]) > datetime.now(timezone.utc)):
        raise ValueError("invalid review")
    for group in ("EURONEXT", "SP500"):
        s = d["summary"][group]
        missing = Counter(r["reason"] for r in d["rows"] if r["group"] == group)
        if missing != s["reasons"] or sum(missing.values()) + s["matched"] != s["total"]:
            raise ValueError("inconsistent partition")
    if not details:
        del d["rows"]
    return d
