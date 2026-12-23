"""Append-only observation evidence. Never used as an approved action registry."""
from collections import Counter
from datetime import datetime
import gzip
from hashlib import sha256
import json
from zoneinfo import ZoneInfo

from .admission import clock
from .terms import ratio


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def extract(meta, raw, cutoff):
    seen = clock(meta["observed_at"])
    if (meta["provider"] != "yahoo" or sha256(raw).hexdigest() != meta["sha256"]
            or meta["complete"] is not False or meta["paper_eligible"] is not False
            or seen > cutoff):
        raise ValueError("unavailable observation")
    result, = json.loads(raw)["chart"]["result"]
    source = result["meta"]
    if any(source[k] != meta[k] for k in ("symbol", "currency")):
        raise ValueError("incorrect listing")
    tz = ZoneInfo(source["exchangeTimezoneName"])
    actions = {}
    for kind, records in result.get("events", {}).items():
        for key, values in records.items():
            effective = datetime.fromtimestamp(values["date"], tz).date().isoformat()
            if kind == "splits":
                if ratio(values["splitRatio"]) != ratio(f'{values["numerator"]}:{values["denominator"]}'):
                    raise ValueError("split terms")
            actions[kind, key] = (effective, values)
    observed = {}
    for row in meta["events"]:
        key = row["kind"], row["provider_key"]
        if key in observed or row.get("published_at") is not None:
            raise ValueError("untrusted event")
        observed[key] = (row["effective_date"], row["values"])
    if canonical(sorted(observed.items())) != canonical(sorted(actions.items())):
        raise ValueError("incomplete or altered metadata")
    return actions


def ingest(db, folder, cutoff):
    db.execute("""CREATE TABLE IF NOT EXISTS observation(
        instrument TEXT, seen TEXT, digest TEXT, identity TEXT,
        PRIMARY KEY(instrument,seen))""")
    db.execute("""CREATE TABLE IF NOT EXISTS lead(
        instrument TEXT, seen TEXT, kind TEXT, provider_key TEXT, effective TEXT, payload TEXT,
        PRIMARY KEY(instrument,seen,kind,provider_key))""")
    counts = Counter()
    with db:
        for path in sorted(folder.glob("*.json")):
            if path.name.startswith("sec-"):
                continue
            meta = json.loads(path.read_bytes())
            uid = meta["instrument_id"]
            seen = meta["observed_at"]
            if uid != path.stem or str(clock(seen).date()) != folder.name:
                raise ValueError("wrong archive")
            raw = gzip.decompress(path.with_suffix(".json.gz").read_bytes())
            actions = extract(meta, raw, cutoff)
            identity = canonical([meta[k] for k in ("symbol", "mic", "currency", "provider")])
            existing = db.execute("SELECT digest,identity FROM observation WHERE instrument=? AND seen=?",
                                  (uid, seen)).fetchone()
            if existing:
                if existing != (meta["sha256"], identity):
                    raise ValueError("immutable observation")
                counts["duplicates"] += 1
                continue
            prior = db.execute("SELECT seen, identity FROM observation WHERE instrument=? ORDER BY seen DESC LIMIT 1",
                               (uid,)).fetchone()
            if prior and (clock(prior[0]) >= clock(seen) or prior[1] != identity):
                raise ValueError("identity or chronology")
            db.execute("INSERT INTO observation VALUES (?,?,?,?)", (uid, seen, meta["sha256"], identity))
            counts["observations"] += 1
            if not actions:
                counts["absence_unproven"] += 1
            for (kind, key), (day, values) in actions.items():
                payload = canonical(values)
                last = db.execute("""SELECT effective,payload FROM lead WHERE instrument=? AND kind=?
                      AND provider_key=? ORDER BY seen DESC LIMIT 1""", (uid, kind, key)).fetchone()
                if last and last != (day, payload):
                    counts["revised"] += 1
                db.execute("INSERT INTO lead VALUES (?,?,?,?,?,?)", (uid, seen, kind, key, day, payload))
                counts[kind] += 1
        if not counts:
            raise ValueError("empty archive")
    return dict(counts=counts, approved=False, execution_authorized=False)
