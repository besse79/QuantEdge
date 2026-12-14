"""Repair a lost local result from a committed observed receipt. Never invokes a cycle."""

import argparse
from datetime import date, datetime, timezone
import fcntl
import json
import os
from pathlib import Path

import psycopg

from quantedge.v2.receipt import claim, lookup
from quantedge.v2.registry import require
from quantedge.v2.replay import unique
from scripts.scheduled_paper import _atomic_json


def reconcile(db, folder, day):
    require(db.read_only and db.execute("SELECT current_database()").fetchone()[0]
            == "quantedge_paper", "read-only isolated PAPER connection required")
    require(day <= datetime.now(timezone.utc).date(), "future claim")
    path = folder / (str(day) + ".json")
    require(folder.stat().st_mode & 0o077 == 0 and not path.is_symlink(), "private state required")
    with (folder / "scheduler.lock").open("rb") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = json.loads(path.read_bytes(), object_pairs_hook=unique)
        schedule = claim(state)
        require(schedule["execution_day"] == str(day)
                and schedule["claim_sha256"] == state["claim_sha256"], "claim mismatch")
        doc = lookup(db, schedule)
        require(doc, "no committed receipt, do not replay")
        if state["status"] == "success":
            require(state["cycle_fingerprint"] == doc["cycle_fingerprint"], "conflicting success")
            return "already_recorded"
        require(state["status"] in ("running", "failed_closed"), "unexpected local state")
        restored = dict(state, status="success", prior_status=state["status"],
                        recovered_at=datetime.now(timezone.utc).isoformat(),
                        result_status=doc["status"], trade_count=len(doc["filled"]),
                        live_execution_authorized=False)
        for key in ("cycle_fingerprint", "new_orders_pending", "pending_total",
                    "quality_status", "data_warning", "mark", "paper_exclusions"):
            restored[key] = doc[key]
        _atomic_json(path, restored)
        return "recovered"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("day", type=date.fromisoformat)
    args = parser.parse_args()
    folder = Path(os.environ.get("QE_PAPER_STATE_DIR", Path.home()/".local/state/quantedge-paper-cycle"))
    with psycopg.connect(os.environ["QE_PAPER_DSN"], connect_timeout=5,
                         options="-c default_transaction_read_only=on -c statement_timeout=5000") as db:
        db.read_only = True
        print(reconcile(db, folder, args.day))


if __name__ == "__main__":
    main()
