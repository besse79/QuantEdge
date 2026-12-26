"""Append-only research intake. No membership approval or ledger access."""
import gzip
import json
import os
import tempfile
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from quantedge.calendar import exchange_sessions
from .intake import inspect_chart, partition
from .replay import unique


def read(raw):
    return json.loads(raw, object_pairs_hook=unique)


def instant(value):
    dt = datetime.fromisoformat(value)
    if dt.utcoffset() is None:
        raise ValueError("naive timestamp")
    return dt.astimezone(timezone.utc)


def observation(doc, session, decision):
    assembled = instant(doc["assembled_at"])
    times = [instant(v["retrieved_utc"]) for v in doc["provenance"].values()]
    if (doc["as_of"] != str(session) or doc["membership_verified"] is not False
            or not times or min(times).date() != session or max(times) > assembled
            or assembled.date() > session + timedelta(days=1) or assembled > decision):
        raise ValueError("invalid observation chronology")
    return assembled


def reference(folder, decision):
    """Late assembly is usable only as a prospective, unapproved observation."""
    hashes = read((folder/"sha256.json").read_bytes())
    def checked(name):
        path = folder / name
        raw = path.read_bytes()
        if path.is_symlink() or sha256(raw).hexdigest() != hashes[name]:
            raise ValueError("archive conflict")
        return raw
    doc = read(checked("candidate.json"))
    sources = {"nasdaq","sp_history","sp_dataset","spy_holdings","wiki","en","listed.json","mkd"}
    if (folder.is_symlink() or (folder/"raw").is_symlink()
            or set(doc["provenance"]) != sources or doc["observed_only"] is not True):
        raise ValueError("invalid archive")
    for name in sources:
        checked("raw/"+name)
        if hashes["raw/"+name] != doc["provenance"][name]["sha256"]:
            raise ValueError("source mismatch")
    identities = {}
    for line in checked("raw/mkd").decode().splitlines():
        symbol, currency, mic, uid, issuer, start = line.split("|")
        key = symbol, currency, mic
        if key in identities or not uid:
            raise ValueError("ambiguous identifier")
        identities[key] = uid, issuer, start
    seen = set()
    for market, currency in (("SP500","USD"), ("EURONEXT","EUR")):
        for row in doc["markets"][market]:
            key = row["symbol"], row["currency"], row["mic"]
            identity = ((row["mkd_candidate"], row["mkd_name"], row["mkd_valid_from"])
                        if "mkd_candidate" in row else None)
            if row["currency"] != currency or key in seen or identities.get(key) != identity:
                raise ValueError("listing conflict")
            seen.add(key)
    at = observation(doc, date.fromisoformat(folder.name), decision)
    return dict(reference_day=folder.name, available_from=at.isoformat(),
                candidate_sha256=hashes["candidate.json"], membership_verified=False,
                execution_authorized=False)


def publish(folder, report):
    raw = json.dumps(report, sort_keys=True, allow_nan=False).encode()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / (sha256(raw).hexdigest() + ".json")
    with tempfile.NamedTemporaryFile(dir=folder) as tmp:
        tmp.write(raw)
        tmp.flush()
        os.fsync(tmp.fileno())
        os.fchmod(tmp.fileno(), 0o400)
        try:
            os.link(tmp.name, target)
        except FileExistsError:
            if target.is_symlink() or target.read_bytes() != raw:
                raise ValueError("archive conflict")
    return target


def run(seed, digest, receipts, output, archive=None):
    now = datetime.now(timezone.utc)
    ref = None
    if archive:
        latest = max(p.parent for p in archive.glob("????-??-??/candidate.json")
                     if p.parent.name < str(now.date()))
        ref = reference(latest, now)
    raw = seed.read_bytes()
    prior = read(raw)
    if (sha256(raw).hexdigest() != digest or prior["execution_authorized"] is not False
            or instant(prior["observed_at"]) > now or not prior["rows"]):
        raise ValueError("untrusted roster")
    members = [{k: r[k] for k in ("symbol","id","mic","currency","sector")}
               for r in prior["rows"]]
    ids = [m["id"] for m in members]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate identity")
    calendars, errors, rows, manifest = {}, {}, [], {}
    for member in members:
        uid, mic = member["id"], member["mic"]
        if str(UUID(uid)) != uid or member["currency"] not in ("EUR","USD"):
            raise ValueError("identity")
        if mic not in calendars:
            calendars[mic] = exchange_sessions(mic, now.date()-timedelta(days=550), now.date())
        try:
            data = (receipts / (uid+".json")).read_bytes()
            meta = read(data)
            seen = instant(meta["observed_at"])
            if (meta["instrument_id"] != uid or meta["mic"] != mic
                    or meta["symbol"] != member["symbol"] or meta["currency"] != member["currency"]
                    or meta["provider"] != "yahoo" or meta["complete"] is not False
                    or meta["quality"] != "staged_unverified" or meta["paper_eligible"] is not False or seen > now
                    or str(seen.date()) != receipts.name):
                raise ValueError("identity or receipt time")
            chart = gzip.decompress((receipts / (uid+".json.gz")).read_bytes())
            row = inspect_chart(chart, meta["sha256"], member, meta["observed_at"],
                                now.isoformat(), calendars[mic])
            rows.append(row)
            manifest[uid] = dict(metadata=sha256(data).hexdigest(), chart=meta["sha256"],
                                 received=meta["observed_at"], session=row["as_of"])
        except FileNotFoundError:
            errors[uid] = "MISSING_RECEIPT"
        except (ValueError, KeyError, TypeError, gzip.BadGzipFile, EOFError) as exc:
            errors[uid] = "INVALID_RECEIPT " + str(exc)[:120]
    return publish(output, dict(execution_authorized=False, checked_at=now.isoformat(),
                   independent_reference=ref, roster_sha256=digest, roster_reference=prior["reference"],
                   receipt_day=receipts.name, receipts=manifest, errors=errors,
                   analysis=None if errors else partition(ids, rows), partial=rows if errors else []))


if __name__ == "__main__":
    import sys
    seed, digest, root, output, archive = sys.argv[1:]
    print(run(Path(seed), digest, Path(root)/str(datetime.now(timezone.utc).date()), Path(output), Path(archive)))
