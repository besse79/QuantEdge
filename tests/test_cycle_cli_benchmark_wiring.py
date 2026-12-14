import json
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from quantedge.scanner import Candidate


class CycleCliBenchmarkWiringTests(unittest.TestCase):
    def test_explicit_resolved_map_is_required_and_passed_to_scanner(self):
        from quantedge import cycle_cli

        now = datetime(2026, 12, 11, 20, tzinfo=timezone.utc)
        day = date(2026, 12, 11)
        iid = "00000000-0000-0000-0000-000000000001"
        identity = {"instrument_id": iid, "symbol": "TEST", "mic": "XPAR",
                    "currency": "EUR", "provider": "yahoo",
                    "valid_from": "2020-01-01", "valid_to": None,
                    "instrument_status": "active", "valid_at": now.isoformat()}
        candidate = Candidate(iid, "yahoo", "EUR", identity)
        benchmark = Candidate("00000000-0000-0000-0000-000000000002",
                              "yahoo", "EUR", dict(identity,
                                  instrument_id="00000000-0000-0000-0000-000000000002",
                                  symbol="BMK"))
        mkd, paper = MagicMock(), MagicMock()
        mkd.__enter__.return_value = mkd
        paper.__enter__.return_value = paper
        paper.read_only = False
        with tempfile.TemporaryDirectory() as temporary:
            manifest_path = Path(temporary) / "approved.json"
            manifest_path.write_text(json.dumps({
                "membership_verified": True, "as_of": "2026-12-10",
                "markets": {"SP500": [], "EURONEXT": []}}), encoding="utf-8")
            with patch.object(cycle_cli, "approved_manifest", return_value=json.loads(manifest_path.read_text())), \
                 patch.object(cycle_cli, "datetime", wraps=datetime) as clock, \
                 patch.object(cycle_cli, "require_observed_paper_configuration",
                              return_value={"mkd_dsn": "mkd", "paper_dsn": "paper",
                                            "benchmark_policy_file": "private-policy",
                                            "allow_staged_simulation": True,
                                            "fx_provider": "ecb", "fee": 0.5, "fractional": True}), \
                 patch.object(cycle_cli, "load_benchmark_policy", return_value={"policy": 1}) as load_policy, \
                 patch.object(cycle_cli.psycopg, "connect", side_effect=[mkd, paper]), \
                 patch.object(cycle_cli, "verify_membership", return_value={iid}), \
                 patch.object(cycle_cli, "verify_current_membership", return_value={}), \
                 patch.object(cycle_cli, "observed_paper_universe",
                              return_value=({"XPAR": [candidate]}, {iid}, [])), \
                 patch.object(cycle_cli, "_latest_common_session",
                              return_value=(day, {"XPAR": now})), \
                 patch.object(cycle_cli, "resolve_benchmarks",
                              return_value={"EUR": benchmark}) as resolve, \
                 patch.object(cycle_cli, "scan_paper_simulation",
                              return_value={"source": "MKD_PAPER_SIMULATION_HISTORY",
                                            "ranked": [], "rejected": []}) as scan, \
                 patch.object(cycle_cli, "merge_paper_simulation_reports",
                              return_value={"source": "MKD_PAPER_SIMULATION_HISTORY",
                                            "ranked": [], "rejected": []}), \
                 patch.object(cycle_cli, "run_eod_paper_cycle", return_value={"status": "recorded"}) as cycle:
                clock.now.return_value = now
                with patch.object(cycle_cli, "require_paper_review", side_effect=ValueError("PAPER blocked")):
                    self.assertRaisesRegex(ValueError, "PAPER blocked", cycle_cli._run_observed_paper, str(manifest_path))
                    cycle.assert_not_called()
                    cycle_cli.psycopg.connect.assert_not_called()
                with patch.object(cycle_cli, "require_paper_review") as guard:
                    cycle_cli._run_observed_paper(str(manifest_path))
                    guard.assert_called_once()
        self.assertIs(cycle.call_args.kwargs["fractional"], True)
        self.assertEqual(cycle.call_args.kwargs["fee"], 0.5)
        load_policy.assert_called_once()
        resolve.assert_called_once_with(mkd, {"policy": 1}, market_mic="XPAR",
                                        currencies={"EUR"}, as_of=unittest.mock.ANY)
        self.assertIs(scan.call_args.kwargs["benchmarks_by_currency"]["EUR"], benchmark)
        self.assertTrue(mkd.read_only)
        self.assertFalse(paper.read_only)


if __name__ == "__main__":
    unittest.main()
