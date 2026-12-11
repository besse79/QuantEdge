import contextlib
import tempfile
import os
import stat
import subprocess
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from scripts.daily_universe_capture import active_mics, capture_due_mics, run_capture_cycle


class Cursor:
    def __init__(self, rows):
        self.rows = rows
        self.result = None
        self.queries = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, query, params=None):
        self.queries.append((query, params))
        self.result = ("on",) if query.startswith("SHOW") else None

    def fetchone(self):
        return self.result

    def fetchall(self):
        return self.rows


class Connection:
    def __init__(self, rows, read_only=True):
        self.read_only = read_only
        self.cursor_value = Cursor(rows)

    def cursor(self):
        return self.cursor_value


class DailyUniverseCaptureTests(unittest.TestCase):
    def test_active_mics_are_read_only_eur_usd_yahoo_scope(self):
        conn = Connection([("XAMS",), ("XNYS",)])
        now = datetime(2026, 12, 11, 22, tzinfo=timezone.utc)
        self.assertEqual(active_mics(conn, as_of=now), ["XAMS", "XNYS"])
        self.assertEqual([q[0].split()[0] for q in conn.cursor_value.queries], ["SHOW", "SELECT"])
        self.assertEqual(conn.cursor_value.queries[1][1], (now, now))

    def test_active_mics_reject_write_connections_and_duplicate_or_invalid_rows(self):
        with self.assertRaisesRegex(ValueError, "explicitly read-only"):
            active_mics(Connection([("XAMS",)], read_only=False),
                        as_of=datetime.now(timezone.utc))
        with self.assertRaisesRegex(ValueError, "duplicate active MICs"):
            active_mics(Connection([("XAMS",), ("XAMS",)]),
                        as_of=datetime.now(timezone.utc))
        with self.assertRaisesRegex(ValueError, "invalid active MIC set"):
            active_mics(Connection([("BAD",)]), as_of=datetime.now(timezone.utc))

    def test_capture_filters_exchange_group_and_leaves_not_ready_sessions_pending(self):
        now = datetime(2026, 12, 11, 22, 30, tzinfo=timezone.utc)
        conn = Connection([])
        calls = []

        def mic_reader(_connection, *, as_of):
            self.assertEqual(as_of, now)
            return ["XAMS", "XNYS"]

        def region_reader(mic, _now):
            return "europe" if mic == "XAMS" else "us"

        def capture(_connection, *, mic, output_dir, now):
            calls.append(mic)
            if mic == "XAMS":
                return {"mic": mic, "as_of": "2026-12-11", "members": 12,
                        "sha256": "a" * 64, "status": "captured", "approval": "pending"}
            raise ValueError("current exchange session is not closed and published yet")

        with tempfile.TemporaryDirectory() as output:
            result = capture_due_mics(conn, group="europe", snapshot_dir=output,
                                      now=now, mic_reader=mic_reader,
                                      capture=capture, region_reader=region_reader)
        self.assertEqual(calls, ["XAMS"])
        self.assertEqual(result["status"], "success")
        self.assertFalse(result["approval_performed"])
        self.assertFalse(result["paper_calls"])
        self.assertFalse(result["ledger_writes"])
        self.assertFalse(result["real_orders"])
        self.assertFalse(result["markets"][0]["paper_eligible"])

    def test_run_cycle_enforces_mkd_success_and_read_only_repeatable_read_connection(self):
        class ReadOnlyConnection:
            read_only = False
            isolation_level = None

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def transaction(self):
                return contextlib.nullcontext()

        connection = ReadOnlyConnection()
        calls = []

        def fake_connect(dsn, **kwargs):
            calls.append((dsn, kwargs))
            return connection

        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            lock_path = root / "daily-eod.lock"
            lock_path.touch()
            state_dir = root / "state"
            with patch("scripts.daily_universe_capture._require_same_day_mkd_success",
                       return_value={"success": True}) as checked, \
                 patch("scripts.daily_universe_capture.capture_due_mics",
                       return_value={"status": "success", "markets": [],
                                     "approval_performed": False, "paper_calls": 0,
                                     "ledger_writes": 0, "real_orders": 0}) as capture:
                report = run_capture_cycle(
                    group="europe", dsn="read-only-test-dsn", snapshot_dir=root / "snapshots",
                    evidence_dir=root / "evidence", mkd_lock_path=lock_path,
                    state_dir=state_dir, now=datetime(2026, 12, 11, 22, 30, tzinfo=timezone.utc),
                    connect=fake_connect)
        self.assertEqual(len(calls), 1)
        self.assertIn("default_transaction_read_only=on", calls[0][1]["options"])
        self.assertTrue(connection.read_only)
        self.assertEqual(connection.isolation_level.name, "REPEATABLE_READ")
        self.assertEqual(checked.call_count, 2)
        capture.assert_called_once()
        self.assertFalse(report["execution_authorized"])

    def test_no_session_is_visible_and_unexpected_capture_errors_are_not_hidden(self):
        conn = Connection([])
        now = datetime(2026, 12, 11, 22, 30, tzinfo=timezone.utc)
        region = lambda _mic, _now: "europe"
        with tempfile.TemporaryDirectory() as output:
            no_due = capture_due_mics(
                conn, group="europe", snapshot_dir=output, now=now,
                mic_reader=lambda *_a, **_kw: ["XAMS"], region_reader=region,
                capture=lambda *_a, **_kw: (_ for _ in ()).throw(
                    ValueError("no completed session today; historical backfill is prohibited")))
        self.assertEqual(no_due["status"], "no_due_session")
        self.assertEqual(no_due["markets"][0]["status"], "skipped_no_closed_current_session")
        with tempfile.TemporaryDirectory() as output:
            with self.assertRaisesRegex(ValueError, "no active EUR/USD"):
                capture_due_mics(
                    conn, group="europe", snapshot_dir=output, now=now,
                    mic_reader=lambda *_a, **_kw: ["XAMS"], region_reader=region,
                    capture=lambda *_a, **_kw: (_ for _ in ()).throw(
                        ValueError("no active EUR/USD MKD listings for this market")))


class InstallUniverseCaptureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="qe-capture-install-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.state = self.root / "systemd-state"
        self.log = self.root / "systemctl.log"
        self.systemctl = self.bin / "systemctl"
        self.systemctl.write_text(
            "#!/bin/sh\n"
            "action=\"$2\"; state=\"$SYSTEMD_STATE\"\n"
            "if [ \"$action\" = is-enabled ] || [ \"$action\" = is-active ]; then\n"
            "  if [ \"$3\" = --quiet ]; then unit=\"$4\"; else unit=\"$3\"; fi\n"
            "  suffix=enabled; [ \"$action\" = is-active ] && suffix=active\n"
            "  grep -qx \"$unit.$suffix\" \"$state\" 2>/dev/null && exit 0; exit 1\n"
            "fi\n"
            "if [ \"$action\" = enable ] && [ \"${FAIL_ENABLE:-0}\" = 1 ]; then exit 1; fi\n"
            "if [ \"$action\" = enable ]; then unit=\"$4\"; echo \"$unit.enabled\" >> \"$state\"; [ \"$3\" = --now ] && echo \"$unit.active\" >> \"$state\"; fi\n"
            "exit 0\n"
        )
        self.systemctl.chmod(0o755)
        self.deploy = self.home / "quantedge-preview"
        self.sha = "a" * 40
        release = self.deploy / "releases" / self.sha
        (release / "systemd").mkdir(parents=True)
        for unit in (
            "quantedge-universe-capture-europe@.service",
            "quantedge-universe-capture-europe@.timer",
            "quantedge-universe-capture-us@.service",
            "quantedge-universe-capture-us@.timer",
        ):
            (release / "systemd" / unit).write_text(f"unit={unit}\n")

    def install(self, **extra):
        env = os.environ.copy()
        env.update({"HOME": str(self.home), "PATH": f"{self.bin}:{env['PATH']}",
                    "SYSTEMCTL_BIN": str(self.systemctl), "SYSTEMD_STATE": str(self.state),
                    "QUANTEDGE_DEPLOY_ROOT": str(self.deploy)})
        env.update(extra)
        return subprocess.run(["bash", str(Path(__file__).parents[1] / "scripts/install_universe_capture.sh"),
                               self.sha], text=True, capture_output=True, env=env, check=False)

    def test_installs_only_pending_capture_timers_with_backup(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        unit_dir = self.home / ".config/systemd/user"
        for name in (
            "quantedge-universe-capture-europe@.service",
            "quantedge-universe-capture-europe@.timer",
            "quantedge-universe-capture-us@.service",
            "quantedge-universe-capture-us@.timer",
        ):
            self.assertTrue((unit_dir / name).is_file())
        snapshot_dir = self.home / "trading-factory-closure/quantedge/universe-snapshots"
        self.assertEqual(stat.S_IMODE(snapshot_dir.stat().st_mode), 0o700)
        self.assertIn("PAPER stays disabled", result.stdout)
        state = self.state.read_text()
        self.assertEqual(state.count(".enabled"), 2)
        self.assertEqual(state.count(".active"), 2)
        backups = list((self.deploy / "backups").glob("universe-capture.*"))
        self.assertEqual(len(backups), 1)
        self.assertTrue((backups[0] / "SHA256SUMS").is_file())

    def test_preserves_conflicting_existing_unit(self):
        target = self.home / ".config/systemd/user/quantedge-universe-capture-us@.timer"
        target.parent.mkdir(parents=True)
        target.write_text("operator-owned unit\n")
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(target.read_text(), "operator-owned unit\n")
        self.assertFalse(self.state.exists())

    def test_failed_timer_activation_restores_installed_units(self):
        result = self.install(FAIL_ENABLE="1")
        self.assertNotEqual(result.returncode, 0)
        unit_dir = self.home / ".config/systemd/user"
        self.assertFalse((unit_dir / "quantedge-universe-capture-europe@.service").exists())
        self.assertFalse((unit_dir / "quantedge-universe-capture-us@.timer").exists())
        self.assertFalse(self.state.exists())


if __name__ == "__main__":
    unittest.main()
