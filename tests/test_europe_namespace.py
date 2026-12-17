"""Europe capture may retry only before Python starts."""
from configparser import ConfigParser
from pathlib import Path
from unittest import TestCase


class EuropeUnit(TestCase):
    def test_namespace_recovery_is_bounded_and_isolated(self):
        path = Path(__file__).resolve().parents[1] / "systemd"
        config = ConfigParser(interpolation=None, strict=False)
        config.read(path / "quantedge-universe-capture-europe@.service")
        unit, service = config["Unit"], config["Service"]
        self.assertEqual(unit["StartLimitBurst"], "2")
        self.assertEqual(unit["StartLimitIntervalSec"], "10min")
        self.assertEqual(service["Type"], "exec")
        self.assertEqual(service["RuntimeMaxSec"], "10min")
        self.assertEqual(service["Restart"], "no")
        self.assertEqual(service["RestartForceExitStatus"], "226")
        self.assertEqual(service["RestartSec"], "45s")
        self.assertTrue(service["ExecStart"].endswith("scripts.daily_universe_capture --group europe"))
        self.assertEqual(service["RestrictAddressFamilies"], "AF_UNIX")
        self.assertEqual(service["ProtectSystem"], "strict")
        self.assertEqual(service["ProtectHome"], "read-only")
        for key in ("PrivateDevices", "PrivateTmp", "NoNewPrivileges",
                    "ProtectControlGroups", "ProtectKernelModules", "ProtectKernelTunables"):
            self.assertTrue(service.getboolean(key))
