"""Offline publication into a new private directory. No cash, price or ledger writes."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3

import psycopg
from quantedge.v2.evidence import latest
from quantedge.v2.filings import compile_review
from quantedge.v2.registry import visible
from quantedge.v2.replay import unique


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    for name in ("cache", "manifest", "extras", "output"):
        parser.add_argument("--"+name, type=Path, required=True)
    opts = parser.parse_args()
    with psycopg.connect(os.environ["QE_PAPER_DSN"], connect_timeout=5,
                         options="-c default_transaction_read_only=on -c statement_timeout=5000") as db:
        db.read_only = True
        db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        if db.info.dbname != "quantedge_paper":
            raise ValueError("unexpected source")
        receipt = latest(db)
        events = visible(db, receipt["as_of"])
    source = json.loads(opts.manifest.read_bytes(), object_pairs_hook=unique)["members"]
    unresolved = sum(r["id"] is None for r in source)
    print("Unresolved references excluded from issuer joins", unresolved)
    source = [r for r in source if r["id"] is not None]
    members = {r["id"]:r for r in source}
    if len(members) != len(source):
        raise ValueError("duplicate identity")
    extras = json.loads(opts.extras.read_bytes(), object_pairs_hook=unique)
    with sqlite3.connect(opts.cache.resolve().as_uri()+"?mode=ro", uri=True) as cache:
        cache.execute("PRAGMA query_only=ON")
        cache.execute("BEGIN")
        doc = compile_review(events, receipt, members, extras, cache)
    raw = json.dumps(doc, sort_keys=True, allow_nan=False).encode()
    digest = sha256(raw).hexdigest()
    opts.output.mkdir(mode=0o700, exist_ok=False)
    (opts.output/digest).write_bytes(raw)
    (opts.output/"current.sha256").write_text(digest)
    print(json.dumps(doc["summary"],sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit("Filing review refused: "+type(exc).__name__) from None
