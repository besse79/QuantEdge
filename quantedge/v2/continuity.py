"""Research diagnostics for overlapping daily corporate action feeds."""
from collections import Counter
import gzip
import json
from urllib.parse import parse_qs, unquote, urlsplit

from .admission import clock
from .observed_actions import extract
from .custody import fingerprint


def window(meta):
    url = urlsplit(meta["url"])
    params = parse_qs(url.query, strict_parsing=True)
    if (url.scheme != "https" or url.netloc != "query1.finance.yahoo.com"
            or unquote(url.path) != "/v8/finance/chart/" + meta["symbol"]
            or params["interval"] != ["1d"] or params["events"] != ["div,splits,capitalGains"]):
        raise ValueError("unexpected coverage query")
    start, = params["period1"]
    end, = params["period2"]
    if not 0 < int(start) < int(end) <= clock(meta["observed_at"]).timestamp():
        raise ValueError("invalid interval")
    return int(start), int(end)


def delta(left, right, before, after):
    start, end = window(left)
    later, latest = window(right)
    identity = ("instrument_id", "symbol", "provider", "currency", "mic")
    if (not start <= later < end < latest or any(left[k] != right[k] for k in identity)
            or clock(left["observed_at"]) >= clock(right["observed_at"])):
        raise ValueError("identity or interval changed")
    changes = []
    for key in sorted(before.keys() | after.keys()):
        old, new = before.get(key), after.get(key)
        if old == new:
            continue
        if not new:
            reason = "OUT_OF_WINDOW" if old[1]["date"] < later else "DISAPPEARED"
        elif not old:
            reason = "NEW_PERIOD" if new[1]["date"] >= end else "LATE_ADDITION"
        else:
            reason = "DATE_CHANGE" if old[0] != new[0] else "REVISION"
        changes.append(dict(kind=key[0], key=key[1], before=old, after=new, reason=reason))
    return changes


def scan(folder, decision):
    result = {}
    for p in sorted(folder.glob("*.json")):
        if p.name.startswith("sec-"):
            continue
        meta = json.loads(p.read_bytes())
        if p.stem != meta["instrument_id"] or str(clock(meta["observed_at"]).date()) != folder.name:
            raise ValueError("unexpected path")
        events = extract(meta, gzip.decompress(p.with_suffix(".json.gz").read_bytes()), decision)
        window(meta)
        result[p.stem] = meta, events
    if not result:
        raise ValueError("empty archive")
    return result


def compare(first, second, decision):
    left = scan(first, decision)
    right = scan(second, decision)
    counts, records = Counter(), []
    for uid in sorted(left.keys() | right.keys()):
        if uid not in left or uid not in right:
            reason = "NEW_ID" if uid in right else "MISSING_ID"
            counts[reason] += 1
            records.append(dict(id=uid, reason=reason))
            continue
        a, before = left[uid]
        b, after = right[uid]
        changes = delta(a, b, before, after)
        counts.update(x["reason"] for x in changes)
        records.append(dict(id=uid, symbol=b["symbol"], before=fingerprint(a),
                            after=fingerprint(b), changes=changes))
    return dict(counts=dict(counts), records=records, approved=False, execution_authorized=False)
