"""Read-only systemd condition. Never claim a cycle without independent evidence."""
import json
import os
from datetime import datetime, timezone, date
from pathlib import Path
import psycopg
from quantedge.v2.membership import approved_manifest
from quantedge.v2.review import readiness, review
from quantedge.v2.venue_review import inspect_venues
from quantedge.paper_authorization import require_observed_paper_configuration
from quantedge.paper_benchmark import load_benchmark_policy
from quantedge.universe import verify_membership, verify_current_membership

def inspect_manifest(path, now, db):
    if path.is_symlink() or not path.is_file():
        return False
    try:
        manifest = approved_manifest(path, None, os.environ.get("QE_MEMBERSHIP_APPROVALS"), now)
    except (ValueError, KeyError, TypeError):
        return False
    if not isinstance(manifest, dict) or manifest.get('membership_verified') is not True:
        return False
    day = date.fromisoformat(manifest['as_of'])
    if not 1 <= (now.date() - day).days <= 14:
        return False
    ids = verify_membership(db, manifest, day=day, provider='yahoo')
    verify_current_membership(db, manifest, as_of=now, provider='yahoo', expected_ids=ids)
    return True

def check():
    now = datetime.now(timezone.utc)
    cfg = require_observed_paper_configuration()
    policy = load_benchmark_policy(cfg['benchmark_policy_file'], as_of=now)
    root = os.environ.get('MKD_APPROVED_MANIFEST_DIR') or os.environ['QE_APPROVED_MANIFEST_DIR']
    if not Path(root).is_absolute() or not Path(root).is_dir():
        raise ValueError('invalid approved manifest directory')
    blockers = []
    if not os.environ.get("QE_MEMBERSHIP_APPROVALS"):
        blockers.append("NO_INDEPENDENT_MEMBERSHIP_REGISTRY")
    with psycopg.connect(cfg['mkd_dsn'], options='-c default_transaction_read_only=on -c statement_timeout=15000') as db:
        db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        if db.execute('SELECT current_database()').fetchone()[0] != 'market_data_hub':
            raise ValueError('unexpected MKD database')
        if not any(inspect_manifest(p, now, db) for p in sorted(Path(root).glob('*.json'), reverse=True)):
            blockers.append('NO_APPROVED_DATED_MEMBERSHIP')
        if not db.execute("SELECT to_regclass('public.corporate_actions') IS NOT NULL").fetchone()[0]:
            blockers.append('MISSING_ACTION_HISTORY')
        elif not db.execute('SELECT EXISTS(SELECT 1 FROM public.corporate_actions WHERE published_at<=ingested_at AND ingested_at<=now() AND ex_date IS NOT NULL AND instrument_id IS NOT NULL)').fetchone()[0]:
            blockers.append('EMPTY_ACTION_HISTORY')
        folder = Path(__file__).resolve().parents[1] / "admission-v2"
        evidence = review(folder, details=True)
        benchmarks = inspect_venues(db, policy, evidence, now)
    blockers.extend(readiness(evidence))
    print(json.dumps(dict(checked_at=now.isoformat(), reviewed_session=evidence["as_of"],
                          report_sha256=evidence["report_sha256"], benchmarks=benchmarks, blockers=sorted(set(blockers)),
                          execution_authorized=False)))
    return 1 if blockers else 0

if __name__ == '__main__':
    try:
        status = check()
    except Exception as exc:
        print('PAPER preflight failed:', type(exc).__name__)
        status = 255
    raise SystemExit(status)
