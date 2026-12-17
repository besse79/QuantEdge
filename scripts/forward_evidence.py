"""Private diagnostics for observed universe files, with no ledger connection."""
import argparse
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile

from quantedge.calendar import exchange_sessions
from quantedge.v2.observations import VENUES, audit
from quantedge.v2.registry import require, stamp
from quantedge.v2.replay import unique


def reconcile(folder, snapshots, now):
    require(folder.is_dir() and not folder.is_symlink() and not snapshots.is_symlink(), "paths")
    checks = json.loads((folder / "sha256.json").read_bytes(), object_pairs_hook=unique)
    for name in ("candidate.json", "raw/nasdaq", "raw/sp_dataset", "raw/spy_holdings", "raw/wiki", "raw/en"):
        file = folder / name
        require(not file.is_symlink() and file.resolve().is_relative_to(folder.resolve()), "path")
        data = file.read_bytes()
        require(data and sha256(data).hexdigest() == checks[name], "archive changed")
        if name == "candidate.json":
            reference = data
    doc = json.loads(reference, object_pairs_hook=unique)
    end = date.fromisoformat(folder.name)
    at = stamp(doc["assembled_at"])
    require(at <= now and end == date.fromisoformat(doc["as_of"]), "observation date")
    out = dict(as_of=str(end), execution_authorized=False, membership_verified=False, groups={})
    for group, venues in VENUES.items():
        calendar = set.intersection(*(
            {s.day for s in exchange_sessions(m, end-timedelta(days=14), end) if s.cutoff <= at}
            for m in venues))
        if end not in calendar or len(calendar) < 5:
            out["groups"][group] = dict(block="NO_COMMON_COMPLETED_SESSION")
            continue
        out["groups"][group] = audit(snapshots, sorted(calendar)[-5], end, at, group,
                                     reference=reference)
    return out


def store(output, result):
    raw = json.dumps(result, sort_keys=True, allow_nan=False).encode()
    output.mkdir(mode=0o700, exist_ok=True)
    require(not output.is_symlink() and not output.stat().st_mode & 0o077, "private output")
    target = output / (sha256(raw).hexdigest() + ".json")
    with tempfile.NamedTemporaryFile(dir=output) as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
        try:
            os.link(stream.name, target)
        except FileExistsError:
            require(not target.is_symlink() and target.read_bytes() == raw, "archive conflict")
    return target.name


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("folder", "snapshots", "output"):
        parser.add_argument("--"+key, type=Path, required=True)
    args = parser.parse_args()
    print(store(args.output, reconcile(args.folder, args.snapshots, datetime.now(timezone.utc))))
