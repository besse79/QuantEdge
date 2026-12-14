import json
import os
import tempfile
import unittest
from datetime import date
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from quantedge.api import app
from quantedge.calendar import exchange_sessions


class TestReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.days = exchange_sessions("XPAR", date(2024, 1, 1), date(2025, 12, 10))[
            -255:
        ]

    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(
            patch.dict(
                os.environ,
                QE_REPLAY_ARCHIVES=str(self.base),
                QE_UNIVERSE_SNAPSHOT_DIR=str(self.base),
                QE_UNIVERSE_APPROVALS=str(self.base / "members.json"),
            )
        )
        self.client = TestClient(app)
        self.s = self.days[-3:]
        self.request = dict(
            mic="XPAR",
            start=str(self.s[0].day),
            end=str(self.s[-1].day),
            fee_per_order=0.5,
            fractional=True,
        )
        self.key = f"XPAR/{self.request['start']}/{self.request['end']}"
        self.panel = dict(
            version=1,
            execution_authorized=False,
            producer="provider",
            assembled_at="2025-12-11T08:00:00Z",
            membership={},
            assets={},
            mic="XPAR",
            as_of=self.request["end"],
        )
        members = []
        for symbol in ["AAA", "BBB"]:
            key = str(uuid4())
            members.append(
                dict(instrument_id=key, symbol=symbol, currency="EUR", mic="XPAR")
            )
            asset = dict(
                symbol=symbol,
                actions=dict(
                    instrument_id=key,
                    complete=True,
                    events=[],
                    basis_verified=True,
                    sha256="a" * 64,
                    observed_at="2025-12-11T00:00:00Z",
                    through=self.request["end"],
                ),
                rows=[],
            )
            asset["actions"]["from"] = str(self.days[0].day)
            for i, s in enumerate(self.days):
                px = 200 if symbol == "AAA" or i == 0 else 150
                if symbol == "AAA" and i == 231:
                    px = 220
                fx = dict(
                    day=str(s.day),
                    rate=1,
                    quality_status="valid",
                    source="MarketDataHub",
                    pair="EUREUR",
                    sha256="b" * 64,
                    revision=1,
                    published_at=s.opens_at.isoformat(),
                    first_available_at=s.opens_at.isoformat(),
                )
                asset["rows"].append(
                    dict(
                        instrument_id=key,
                        day=str(s.day),
                        mic="XPAR",
                        currency="EUR",
                        source="MarketDataHub",
                        quality_status="valid",
                        revision=1,
                        complete=True,
                        basis="raw",
                        sha256="d" * 64,
                        first_available_at=s.cutoff.isoformat(),
                        published_at=s.closes_at.isoformat(),
                        open=px,
                        high=px,
                        low=px,
                        close=px,
                        volume=100,
                        fx=fx,
                    )
                )
            self.panel["assets"][key] = asset
        self.first = next(iter(self.panel["assets"].values()))
        hashes = {}
        (self.base / "XPAR").mkdir()
        for i, s in enumerate(self.s):
            day = str(s.day)
            raw = json.dumps(
                dict(
                    schema_version=1,
                    mic="XPAR",
                    as_of=day,
                    source_url="https://source.invalid/list",
                    source_sha256="e" * 64,
                    universe_kind="OFFICIAL_CONSTITUENTS",
                    members=members if i == 0 else members[1:],
                )
            ).encode()
            (self.base / "XPAR" / (day + ".json")).write_bytes(raw)
            digest = sha256(raw).hexdigest()
            hashes[day] = dict(
                approver="other", approved_at=s.cutoff.isoformat(), sha256=digest
            )
            self.panel["membership"][day] = dict(
                sha256=digest,
                published_at=s.opens_at.isoformat(),
                available_at=s.opens_at.isoformat(),
                valid_from=day,
                valid_to=day,
            )
        (self.base / "members.json").write_text(json.dumps(dict(XPAR=hashes)))

    def post(self, reviewer="qa"):
        raw = json.dumps(self.panel).encode()
        digest = sha256(raw).hexdigest()
        (self.base / (digest + ".json")).write_bytes(raw)
        (self.base / "approvals.json").write_text(
            json.dumps(
                {
                    self.key: dict(
                        sha256=digest,
                        reviewer=reviewer,
                        reviewed_at="2025-12-12T00:00:00Z",
                    )
                }
            )
        )
        response = self.client.post("/portfolio-backtest", json=self.request)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_following_open_exit_and_fees(self):
        out = self.post()
        self.assertEqual(out["status"], "EXPLORATORY")
        self.assertFalse(out["execution_authorized"])
        self.assertEqual([x["side"] for x in out["trades"]], ["BUY", "SELL"])
        self.assertEqual(out["trades"][0]["day"], str(self.s[1].day))
        self.assertEqual(out["metrics"]["final_equity_eur"], 499)
        self.assertIsNone(out["metrics"]["annualized_return"])
        self.request["fractional"] = False
        self.assertEqual(self.post()["metrics"]["trade_count"], 0)

    def test_approval_and_unavailable_actions(self):
        self.assertEqual(self.post("provider")["status"], "NO_GO")
        self.first["actions"]["events"] = ["unknown"]
        self.assertEqual(self.post()["status"], "NO_GO")

    def test_late_revision_or_fx(self):
        bar = self.first["rows"][0]
        with patch.dict(bar, first_available_at=self.s[0].cutoff.isoformat()):
            self.assertEqual(self.post()["status"], "NO_GO")
        with patch.dict(bar["fx"], first_available_at=self.days[0].cutoff.isoformat()):
            self.assertEqual(self.post()["status"], "NO_GO")
        self.first["rows"].pop()
        self.assertEqual(self.post()["status"], "NO_GO")

    def test_membership_available_too_late(self):
        self.panel["membership"][self.request["start"]]["available_at"] = self.s[
            1
        ].opens_at.isoformat()
        self.assertEqual(self.post()["status"], "NO_GO")

    def test_bad_fx_and_unaudited_coverage(self):
        fx = self.first["rows"][0]["fx"]
        with patch.dict(fx, day=str(self.days[0].day.replace(year=2023))):
            self.assertEqual(self.post()["status"], "NO_GO")
        self.first["actions"]["observed_at"] = self.s[0].opens_at.isoformat()
        self.assertEqual(self.post()["status"], "NO_GO")

    def test_proxy_or_renamed_listing(self):
        day = str(self.s[-1].day)
        path = self.base / "XPAR" / (day + ".json")
        source = json.loads(path.read_bytes())
        approvals = self.base / "members.json"
        for change in ["proxy", "rename"]:
            doc = json.loads(json.dumps(source))
            if change == "proxy":
                doc["universe_kind"] = "ETF_PROXY"
            else:
                doc["members"][0]["symbol"] = "NEW"
            raw = json.dumps(doc).encode()
            path.write_bytes(raw)
            reg = json.loads(approvals.read_bytes())
            digest = sha256(raw).hexdigest()
            reg["XPAR"][day]["sha256"] = self.panel["membership"][day]["sha256"] = (
                digest
            )
            approvals.write_text(json.dumps(reg))
            self.assertEqual(self.post()["status"], "NO_GO")
