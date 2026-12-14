import os, subprocess, tempfile, unittest, json
from unittest.mock import patch
from pathlib import Path
from datetime import date
from scripts.scheduled_scanner import wait_for_mkd_success


class BusTests(unittest.TestCase):
    def test_scope_and_evidence(self):
        def missing(*a, **kw):
            raise subprocess.CalledProcessError(
                1,
                "systemctl",
                stderr="Failed to connect to bus: No such file or directory",
            )

        with (
            tempfile.TemporaryDirectory() as d,
            patch.dict(os.environ, QE_ENABLE_PAPER="0"),
        ):

            def check(opt=True):
                return wait_for_mkd_success(
                    evidence_dir=d,
                    utc_day=date(2026, 12, 12),
                    paris_day=date(2026, 12, 12),
                    timer_unit="timer",
                    service_unit="service",
                    runner=missing,
                    research_fallback=opt,
                    wait_seconds=0,
                )

            with self.assertRaises(subprocess.CalledProcessError):
                check(False)
            with self.assertRaises(TimeoutError):
                check()
            path = Path(d) / "daily-20261212T130001Z.json"
            good = dict(
                success=True,
                dry_run=False,
                errors=[],
                failed=[],
                expected=800,
                processed=800,
                start="2026-12-05",
                end_exclusive="2026-12-12",
            )
            for k, v in [
                ("dry_run", True),
                ("failed", ["x"]),
                ("errors", ["x"]),
                ("processed", 799),
                ("success", False),
                ("start", "2026-12-03"),
            ]:
                path.write_text(json.dumps({**good, k: v}))
                with self.assertRaises(RuntimeError):
                    check()
            path.write_text(json.dumps(good))
            self.assertEqual(check()["source"], "MKD_REPORT_WITHOUT_USER_BUS")
            with patch.dict(os.environ, QE_ENABLE_PAPER="1"):
                with self.assertRaises(subprocess.CalledProcessError):
                    check()

    def test_response_time_does_not_authorize_future_or_current_session(self):
        from scripts.scheduled_scanner import _summarize_observed_research as check
        from datetime import datetime

        report = dict(
            source="MKD_MIXED_RESEARCH",
            scanner_mode="MKD_UNVERIFIED_RESEARCH_ONLY",
            paper_eligible=False,
            backtest_eligible=False,
            certified=False,
            research_only=True,
            ranked=[],
            rejected=[],
            unique_candidates=0,
            end="2026-12-11",
            as_of="2026-12-12T13:05:01+00:00",
        )
        now = datetime.fromisoformat("2026-12-12T13:05:02+00:00")
        check("BATS", report, now=now)
        with self.assertRaises(RuntimeError):
            check("BATS", dict(report, end="2026-12-12"), now=now)
        with self.assertRaises(RuntimeError):
            check("BATS", dict(report, as_of="2026-12-12T13:05:03+00:00"), now=now)


class LocalManager(unittest.TestCase):
    def test_scoped(self):
        from scripts.scheduled_scanner import _read_mkd_bus

        with patch("subprocess.check_output") as run:
            self.assertRaises(ValueError, _read_mkd_bus, "unknown.service", ["Result"])
            self.assertRaises(
                ValueError, _read_mkd_bus, "mkd-daily-eod.service", ["Environment"]
            )
            run.assert_not_called()

    def test_timestamp(self):
        from scripts.scheduled_scanner import _systemd_properties

        def unavailable(*a, **kw):
            raise subprocess.CalledProcessError(
                1, "systemctl", stderr="Failed to connect to bus: No data available"
            )

        with patch(
            "subprocess.check_output",
            side_effect=['{"data":["/unit"]}', '{"data":1797268500000000}'],
        ) as run:
            r = _systemd_properties(
                "mkd-daily-eod.timer", ["LastTriggerUSec"], runner=unavailable
            )
            self.assertEqual(r["LastTriggerUSec"], "2026-12-14 18:15:00+01:00")
            self.assertIn(
                f"--address=unix:path=/run/user/{os.getuid()}/bus",
                run.call_args.args[0],
            )

    def test_bad_reply(self):
        from scripts.scheduled_scanner import _read_mkd_bus

        with patch(
            "subprocess.check_output",
            side_effect=['{"data":["/unit"]}', '{"data":true}'],
        ):
            self.assertRaises(
                RuntimeError, _read_mkd_bus, "mkd-daily-eod.timer", ["LastTriggerUSec"]
            )

    def test_digest_matches_parsed_bytes_and_refuses_symlinks(self):
        from scripts.scheduled_scanner import _latest_daily_report
        from hashlib import sha256

        with tempfile.TemporaryDirectory() as root:
            data = b'{"ok":true}\n'
            path = Path(root) / "daily-20261212T130001Z.json"
            path.write_bytes(data)
            path.chmod(0o600)
            day = date(2026, 12, 12)
            self.assertEqual(
                _latest_daily_report(root, day)[2:],
                ({"ok": True}, sha256(data).hexdigest()),
            )
            path.chmod(0o666)
            self.assertRaises(RuntimeError, _latest_daily_report, root, day)
            target = path.rename(Path(root) / "original")
            target.chmod(0o600)
            path.symlink_to(target)
            self.assertRaises(RuntimeError, _latest_daily_report, root, day)
