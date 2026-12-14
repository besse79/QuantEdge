from datetime import datetime, date
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch, MagicMock
from uuid import uuid4

from quantedge.v2.membership import approved_manifest
from quantedge.universe import verify_current_membership


class Approval(TestCase):
    def setUp(self):
        self.now = datetime.fromisoformat("2026-01-05T13:00:00Z")
        root = Path(self.enterContext(TemporaryDirectory()))
        self.path = root/"manifests"/"day.json"
        self.path.parent.mkdir()
        self.registry = root/"protected"/"approvals.json"
        sources = self.registry.parent/"sources"
        sources.mkdir(parents=True)
        markets = {}
        evidence = {}
        for label, mic, c in [("SP500","XNYS","USD"), ("EURONEXT","XPAR","EUR")]:
            markets[label] = [dict(symbol=label, currency=c, mic=mic, mkd_candidate=str(uuid4()))]
            payload = label.encode()
            digest = sha256(payload).hexdigest()
            (sources/digest).write_bytes(payload)
            evidence[label] = dict(kind="OFFICIAL_CONSTITUENTS", proxy=False, complete=True, count=1,
                                   url="https://example.org/"+label, sha256=digest, valid_from="2026-01-02",
                                   valid_through="2026-01-05", published_at="2026-01-02T18:00:00Z",
                                   observed_at="2026-01-02T20:00:00Z")
        self.manifest = dict(as_of="2026-01-02", membership_verified=True, markets=markets)
        self.path.write_text(json.dumps(self.manifest))
        self.digest = sha256(self.path.read_bytes()).hexdigest()
        self.grant = dict(as_of="2026-01-02", approved=True, reviewer="operator", producer="collector",
                          approved_at="2026-01-05T12:00:00Z", sources=evidence)

    def verify(self):
        self.registry.write_text(json.dumps(dict(schema_version=1,approvals={self.digest:self.grant})))
        return approved_manifest(self.path, self.digest, str(self.registry), self.now)

    def test_exact_exhibits(self):
        self.assertEqual(self.verify(), self.manifest)
        key = self.grant["sources"]["SP500"]["sha256"]
        (self.registry.parent/"sources"/key).write_bytes(b"different document")
        self.assertRaisesRegex(ValueError, "changed exhibit", self.verify)
        self.path.write_text("{}")
        self.assertRaisesRegex(ValueError, "manifest changed", self.verify)

    def test_no_proxy_or_self_approval(self):
        for override in (dict(reviewer=" COLLECTOR "), dict(approved=False),
                         dict(approved_at="2026-01-05T13:00:01Z")):
            with patch.dict(self.grant,override):
                self.assertRaises(ValueError,self.verify)
        for override in (dict(proxy=True), dict(kind="ETF"), dict(complete=False), dict(count=2),
                         dict(valid_through="2026-01-04"), dict(kind="LISTING_DIRECTORY"),
                         dict(observed_at="2026-01-05T12:30:00Z")):
            with patch.dict(self.grant["sources"]["EURONEXT"],override):
                self.assertRaises(ValueError,self.verify)

    def test_same_set_two_swapped_symbols(self):
        db = MagicMock()
        ids = [g[0]["mkd_candidate"] for g in self.manifest["markets"].values()]
        db.cursor.return_value.__enter__.return_value.fetchall.side_effect = [
            [(v,date(2025,1,1),None,"active")] for v in reversed(ids)
        ]
        self.assertRaisesRegex(ValueError, "changed instrument", verify_current_membership,
                               db,self.manifest,as_of=self.now,provider="yahoo",expected_ids=set(ids))

    def test_denial_applies_even_to_matching_registry(self):
        from quantedge.v2.review import require_paper_review
        evidence = dict(reference_sha256=self.digest, mode="prospective", individual=1,
                        global_blocks=[], exclusions={}, state="ADMITTED", paper_eligible=True)
        with patch("quantedge.v2.review.review", return_value=evidence):
            self.assertRaisesRegex(ValueError, "OUT_OF_SAMPLE", require_paper_review, self.digest)
            evidence["out_of_sample_approved"] = True
            self.assertRaisesRegex(ValueError, "MISMATCH", require_paper_review, "0"*64)
            evidence["mode"] = "historical"
            self.assertRaisesRegex(ValueError, "PROSPECTIVE_REQUIRED", require_paper_review, self.digest)
