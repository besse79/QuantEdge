import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from scripts.scheduled_paper import run_scheduled_paper


class ScheduledPaperTests(unittest.TestCase):
    def test_observed_mode_persists_pending_order_without_same_cycle_fill(self):
        now = datetime(2026, 12, 8, 14, 5, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            evidence, manifests, state = (root / "evidence", root / "manifests",
                                          root / "state")
            evidence.mkdir()
            manifests.mkdir()
            (root / "mkd.lock").touch()
            manifest = {"membership_verified": True, "as_of": "2026-12-07",
                        "markets": {
                            "SP500": [{"mic": "XNYS", "currency": "USD"}],
                            "EURONEXT": [{"mic": "XPAR", "currency": "EUR"}],
                        }}
            (manifests / "approved.json").write_text(json.dumps(manifest), encoding="utf-8")
            env = {
                "QE_ENABLE_PAPER": "1", "QE_PAPER_ISOLATED": "1",
                "QE_PAPER_OBSERVED_MODE": "1",
                "QE_PAPER_BENCHMARKS_FILE": str(root / "benchmarks.json"),
                "MKD_DSN": "dbname=market_data_hub host=/tmp/mkd port=5432",
                "QE_PAPER_DSN": "dbname=quantedge_paper host=/tmp/isolated port=55432",
                "QE_MKD_EVIDENCE_DIR": str(evidence),
                "QE_MKD_LOCK_FILE": str(root / "mkd.lock"),
                "QE_PAPER_STATE_DIR": str(state),
                "QE_APPROVED_MANIFEST_DIR": str(manifests),
            }
            runner = unittest.mock.Mock(return_value=unittest.mock.Mock(
                stdout=json.dumps({"status": "recorded", "filled": [],
                                   "execution_authorized":False, "live_execution_authorized":False,
                                   "new_orders_pending": 2,
                                   "pending_total": 2,
                                   "paper_exclusions": [{"symbol": "CSG.AS",
                                       "reason_code": "TEMPORARILY_EXCLUDED_INCOMPLETE_MKD_HISTORY"}],
                                   "quality_status": "staged_unverified",
                                   "data_warning": "staged_unverified — simulation PAPER uniquement, non certifiée"}),
                returncode=0))
            with patch("scripts.scheduled_paper.wait_for_mkd_success",
                       return_value={"sha256": "a"*64, "success": True}):
                with patch("scripts.scheduled_paper.require_paper_review", side_effect=ValueError("PAPER blocked")):
                    self.assertRaisesRegex(ValueError, "PAPER blocked", run_scheduled_paper,
                                           now=now, environ=env, runner=runner)
                runner.assert_not_called()
                self.assertFalse(list(state.glob("*.json")))
                with patch("scripts.scheduled_paper.require_paper_review"), patch("scripts.scheduled_paper.approved_manifest"):
                    result = run_scheduled_paper(now=now, environ=env, runner=runner)
            self.assertEqual(result["status"], "success")
            self.assertEqual(result["trade_count"], 0)
            self.assertEqual(result["result_status"], "recorded")
            self.assertEqual(result["quality_status"], "staged_unverified")
            self.assertIn("staged_unverified", result["data_warning"])
            self.assertEqual(result["new_orders_pending"], 2)
            self.assertEqual(result["paper_exclusions"][0]["symbol"], "CSG.AS")
            self.assertFalse(result["live_execution_authorized"])
            args = runner.call_args.args[0]
            self.assertIn("--observed-paper", args)
            self.assertEqual(args[args.index("--claim-sha256")+1], result["claim_sha256"])
            self.assertEqual(args[args.index("--manifest-sha256")+1],result["manifest_sha256"])
            self.assertNotIn("--execute-paper", args)

    def test_cet_1405_blocks_until_xnys_session_close(self):
        # 14:05 CET is 13:05 UTC, well before the XNYS close (21:00 UTC).
        now = datetime(2026, 12, 8, 13, 5, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            evidence, manifests, state = (root / "evidence", root / "manifests",
                                          root / "state")
            evidence.mkdir()
            manifests.mkdir()
            (root / "mkd.lock").touch()
            manifest = {"membership_verified": True, "as_of": "2026-12-07",
                        "markets": {
                            "SP500": [{"mic": "XNYS", "currency": "USD"}],
                            "EURONEXT": [{"mic": "XPAR", "currency": "EUR"}],
                        }}
            manifest_path = manifests / "approved.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            env = {
                "QE_ENABLE_PAPER": "1", "QE_PAPER_ISOLATED": "1",
                "MKD_DSN": "dbname=market_data_hub host=/tmp/mkd port=5432",
                "QE_PAPER_DSN": "dbname=quantedge_paper host=/tmp/isolated port=55432",
                "QE_MKD_EVIDENCE_DIR": str(evidence),
                "QE_MKD_LOCK_FILE": str(root / "mkd.lock"),
                "QE_PAPER_STATE_DIR": str(state),
                "QE_APPROVED_MANIFEST_DIR": str(manifests),
            }
            runner = unittest.mock.Mock()
            with patch("scripts.scheduled_paper.wait_for_mkd_success",
                       return_value={"sha256": "a"*64, "success": True}):
                result = run_scheduled_paper(now=now, environ=env, runner=runner)
            self.assertEqual(result["status"], "not_ready")
            self.assertIn("not complete yet", result["reason"])
            self.assertFalse(result["execution_authorized"])
            runner.assert_not_called()
            self.assertFalse(list(state.glob("*.json")))

    def test_scheduler_never_replays_previous_day_fill(self):
        now = datetime(2026, 12, 9, 23, 30, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            evidence, manifests, state = (root / "evidence", root / "manifests",
                                          root / "state")
            evidence.mkdir()
            manifests.mkdir()
            (root / "mkd.lock").touch()
            (manifests / "approved.json").write_text(json.dumps({
                "membership_verified": True, "as_of": "2026-12-07",
                "markets": {
                    "SP500": [{"mic": "XNYS", "currency": "USD"}],
                    "EURONEXT": [{"mic": "XPAR", "currency": "EUR"}],
                }}), encoding="utf-8")
            env = {
                "QE_ENABLE_PAPER": "1", "QE_PAPER_ISOLATED": "1",
                "MKD_DSN": "dbname=market_data_hub host=/tmp/mkd port=5432",
                "QE_PAPER_DSN": "dbname=quantedge_paper host=/tmp/isolated port=55432",
                "QE_MKD_EVIDENCE_DIR": str(evidence),
                "QE_MKD_LOCK_FILE": str(root / "mkd.lock"),
                "QE_PAPER_STATE_DIR": str(state),
                "QE_APPROVED_MANIFEST_DIR": str(manifests),
            }
            runner = unittest.mock.Mock()
            with patch("scripts.scheduled_paper.wait_for_mkd_success",
                       return_value={"sha256": "a"*64, "success": True}):
                result = run_scheduled_paper(now=now, environ=env, runner=runner)
            self.assertEqual(result["status"], "not_ready")
            self.assertIn("not today", result["reason"])
            runner.assert_not_called()
            self.assertFalse(list(state.glob("*.json")))


if __name__ == "__main__":
    unittest.main()
