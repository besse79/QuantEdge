import contextlib
import io
import json
import tempfile
import unittest
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from quantedge.offline_cli import main
from quantedge.qualification import qualify


class OfflineCLITests(unittest.TestCase):
    def test_opening_evidence_controls_fills_and_rejects_late_or_duplicate_data(self):
        days = [date(2020, 1, 1), date(2020, 1, 2)]
        def stamp(day, hour):
            return datetime.combine(day, time(hour), tzinfo=timezone.utc).isoformat()
        rows = [dict(day=d.isoformat(), revision=1, open=10, close=10,
                     currency="USD", quality_status="valid", published_at=stamp(d, 17),
                     first_available_at=stamp(d, 17)) for d in days]
        sessions = [dict(day=d.isoformat(), opens_at=stamp(d, 9),
                         closes_at=stamp(d, 17), cutoff=stamp(d, 18)) for d in days]
        evidence = dict(day=days[1].isoformat(), price=8,
                        observed_at=stamp(days[1], 9), available_at=stamp(days[1], 9))
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / name for name in ("revisions.json", "sessions.json", "opening.json")]
            for path, data in zip(paths, (rows, sessions, [evidence])):
                path.write_text(json.dumps(data))
            args = ["--revisions", str(paths[0]), "--sessions", str(paths[1]),
                    "--opening-evidence", str(paths[2]), "--currency", "USD",
                    "--history-start", days[0].isoformat()]
            output = io.StringIO()
            with patch("socket.socket", side_effect=AssertionError("network access")), contextlib.redirect_stdout(output):
                main(args)
            report = json.loads(output.getvalue())
            fx_path = Path(directory) / "fx.json"
            fx_path.write_text(json.dumps([dict(day=days[0].isoformat(), revision=1,
                base="EUR", quote="USD", rate="1.25", quality_status="valid",
                published_at=stamp(days[0], 17), first_available_at=stamp(days[0], 17))]))
            marked_output = io.StringIO()
            with patch("socket.socket", side_effect=AssertionError("network access")), contextlib.redirect_stdout(marked_output):
                main(args + ["--fx-revisions", str(fx_path)])
            marked = json.loads(marked_output.getvalue())
            self.assertFalse(marked["paper_eligible"])
            self.assertEqual(marked["eur_valuation"]["strategy"][0]["equity_eur"], "400.00")
            self.assertEqual(marked["eur_valuation"]["benchmark"][0]["fx_revision"]["revision"], 1)
            self.assertEqual(marked["eur_valuation"]["metrics"]["baseline_day"], days[0].isoformat())
            self.assertEqual(marked["eur_valuation"]["metrics"]["end_day"], days[1].isoformat())
            self.assertFalse(marked["eur_valuation"]["metrics"]["benchmark"]["paper_eligible"])
            self.assertEqual(marked["result"], report["result"])
            self.assertEqual(report["execution_assumption"], "caller_supplied_opening_evidence")
            self.assertFalse(report["paper_eligible"])
            self.assertEqual(report["benchmark_result"]["trades"][0]["price"], 8)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                main(args + ["--audit-history"])
            audited_report = json.loads(output.getvalue())
            self.assertEqual(audited_report["run_parameters"], {
                "currency": "USD", "history_start": days[0].isoformat(),
                "calendar_name": None, "initial_cash": 500.0,
                "fee_per_order": 0.0, "sizing": "signal_close", "sessions": sessions,
            })
            self.assertEqual(audited_report["decision_audit"], [
                {"day": days[0].isoformat(), "strategy": "momentum", "target": None},
                {"day": days[0].isoformat(), "strategy": "buy_and_hold", "target": True},
                {"day": days[1].isoformat(), "strategy": "momentum", "target": None},
                {"day": days[1].isoformat(), "strategy": "buy_and_hold", "target": True},
            ])
            self.assertEqual(audited_report["result"], report["result"])
            self.assertEqual(audited_report["benchmark_result"], report["benchmark_result"])
            audit = audited_report["history_audit"]
            self.assertEqual([entry["day"] for entry in audit], [d.isoformat() for d in days])
            self.assertEqual(audit[0]["revisions"][0]["revision"], 1)
            self.assertEqual(audit[1]["revisions"][1]["first_available_at"], stamp(days[1], 17))
            execution = audited_report["execution_audit"][0]
            self.assertEqual(execution["price"], 8)
            self.assertEqual(execution["opening_evidence"]["available_at"], stamp(days[1], 9))
            self.assertEqual(execution["history_revision"]["open"], 10)
            self.assertEqual(execution["history_cutoff"], stamp(days[1], 18))
            self.assertEqual(execution["price"], audited_report["benchmark_result"]["trades"][0]["price"])
            output = io.StringIO()
            without_evidence = args[:4] + args[6:]
            with contextlib.redirect_stdout(output):
                main(without_evidence + ["--audit-history"])
            execution = json.loads(output.getvalue())["execution_audit"][0]
            self.assertEqual(execution["source"], "retrospective_session_open")
            self.assertEqual(execution["price"], 10)
            self.assertIsNone(execution["opening_evidence"])
            paths[2].write_text(json.dumps([dict(evidence, available_at=stamp(days[1], 10))]))
            with self.assertRaisesRegex(ValueError, "invalid opening evidence"):
                main(args)
            paths[2].write_text(json.dumps([evidence, evidence]))
            with self.assertRaisesRegex(ValueError, "duplicate opening evidence"):
                main(args)
            paths[2].write_text("[]")
            with self.assertRaisesRegex(ValueError, "cover every execution session"):
                main(args)

    def test_replay_is_point_in_time_and_research_only(self):
        start = date(2020, 1, 1)
        days = [start + timedelta(days=i) for i in range(255)]
        def stamp(day, hour):
            return datetime.combine(day, time(hour), tzinfo=timezone.utc).isoformat()
        rows = [dict(day=day.isoformat(), revision=1, open=10, close=10 + i / 100,
                     currency="EUR", quality_status="valid", published_at=stamp(day, 17),
                     first_available_at=stamp(day, 17)) for i, day in enumerate(days)]
        # A late invalid correction must not affect earlier signals, but must
        # abort as soon as it becomes visible.
        correction = dict(rows[0], revision=2, quality_status="invalid",
                          published_at=stamp(days[-1], 17), first_available_at=stamp(days[-1], 17))
        sessions = [dict(day=day.isoformat(), opens_at=stamp(day, 9),
                         closes_at=stamp(day, 17), cutoff=stamp(day, 18)) for day in days[-3:-1]]
        with tempfile.TemporaryDirectory() as directory:
            revision_path = Path(directory) / "revisions.json"
            session_path = Path(directory) / "sessions.json"
            revision_path.write_text(json.dumps(rows + [correction]))
            session_path.write_text(json.dumps(sessions))
            args = ["--revisions", str(revision_path), "--sessions", str(session_path),
                    "--currency", "EUR", "--history-start", start.isoformat()]
            output = io.StringIO()
            with patch("socket.socket", side_effect=AssertionError("network access")), contextlib.redirect_stdout(output):
                main(args)
            report = json.loads(output.getvalue())
            self.assertFalse(report["paper_eligible"])
            self.assertEqual(report["source"], "OFFLINE_UNCERTIFIED_RESEARCH")
            self.assertEqual(report["result"]["trades"][0]["day"], days[-2].isoformat())
            self.assertFalse(report["metrics"]["benchmark"]["paper_eligible"])
            with self.assertRaisesRegex(ValueError, "qualified history"):
                qualify(report, [], universe_verified=True)
            sessions.append(dict(day=days[-1].isoformat(), opens_at=stamp(days[-1], 9),
                                 closes_at=stamp(days[-1], 17), cutoff=stamp(days[-1], 18)))
            session_path.write_text(json.dumps(sessions))
            with self.assertRaisesRegex(ValueError, "unqualified MKD history"):
                main(args)

    def test_invalid_revision_manifest_rejected(self):
        from quantedge.offline_cli import parse_revisions
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "revisions.json"
            path.write_text("[]")
            with self.assertRaisesRegex(ValueError, "nonempty"):
                parse_revisions(path)


if __name__ == "__main__":
    unittest.main()
