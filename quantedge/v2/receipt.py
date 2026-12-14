"""One durable receipt per observed UTC scheduler day, in the posting transaction."""

from datetime import date, timezone
from hashlib import sha256
import json
import re
from pathlib import Path

from .registry import require, stamp
from .replay import unique


def load_manifest_with_digest(path, expected=None):
    raw = Path(path).read_bytes()
    digest = sha256(raw).hexdigest()
    if expected is not None:
        require(digest == expected, "membership manifest changed")
    return json.loads(raw, object_pairs_hook=unique), digest


def read_manifest(path, expected=None):
    return load_manifest_with_digest(path, expected)[0]


def claim(state):
    day = date.fromisoformat(state["execution_day"])
    require(day.isoformat() == state["execution_day"]
            and day == stamp(state["started_at"]).astimezone(timezone.utc).date()
            and state["execution_authorized"] is False, "scheduler date")
    identity = {k: state[k] for k in (
        "execution_day", "started_at", "manifest_sha256", "mkd_report_sha256"
    )}
    for key in ("manifest_sha256", "mkd_report_sha256"):
        require(re.fullmatch("[a-f0-9]{64}", identity[key]), "scheduler evidence")
    raw = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    return dict(execution_day=str(day), claim_sha256=sha256(raw).hexdigest())


def store(db, schedule, result):
    doc = dict(result, **schedule)
    body = json.dumps(doc, allow_nan=False, sort_keys=True)
    updated = db.execute(
        """UPDATE qe_paper_observed_cycle SET schedule_day=%s, schedule_receipt=%s::jsonb
           WHERE cycle_fingerprint=%s AND schedule_day IS NULL""",
        (schedule["execution_day"], body, result["cycle_fingerprint"]),
    )
    require(updated.rowcount == 1, "failed to attach receipt")


def lookup(db, schedule):
    row = db.execute(
        """SELECT cycle_fingerprint, schedule_receipt FROM qe_paper_observed_cycle
           WHERE schedule_day=%s""", (schedule["execution_day"],)
    ).fetchone()
    if not row:
        return None
    fingerprint, doc = row
    require(all(doc[k] == schedule[k] for k in ("execution_day", "claim_sha256"))
            and doc["cycle_fingerprint"] == fingerprint
            and doc["execution_authorized"] is False
            and doc["live_execution_authorized"] is False
            and doc["status"] == "recorded", "inconsistent scheduler receipt")
    return doc
