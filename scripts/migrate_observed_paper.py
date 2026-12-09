"""Explicit additive setup for the pending-open PAPER ledger.

Run only after taking a PostgreSQL backup and stopping the PAPER scheduler.
This command deliberately is not called by either scheduler or cycle runner.
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from quantedge.paper_ledger import initialize, require_observed_paper_schema


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--backup", required=True,
                        help="path to a completed pg_dump backup of the PAPER database")
    args = parser.parse_args()
    backup = Path(args.backup)
    if not backup.is_file() or backup.stat().st_size == 0:
        raise SystemExit("refusing schema setup without a non-empty PostgreSQL backup")
    try:
        subprocess.run(["pg_restore", "--list", str(backup)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit("refusing schema setup; pg_restore could not verify the backup") from exc
    dsn = os.environ.get("QE_PAPER_DSN")
    if not dsn:
        raise SystemExit("QE_PAPER_DSN is required")
    with psycopg.connect(dsn) as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_database()")
            if cursor.fetchone()[0] != "quantedge_paper":
                raise SystemExit("refusing schema setup outside quantedge_paper")
            cursor.execute("SELECT pg_advisory_xact_lock(81722026)")
        initialize(connection)
        require_observed_paper_schema(connection)
    print("observed PAPER schema installed and verified; no orders or data were created")


if __name__ == "__main__":
    main()
