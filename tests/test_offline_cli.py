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
