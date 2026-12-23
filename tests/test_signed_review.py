import json
from hashlib import sha256
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from quantedge.v2.signed_review import verified_lookup


class SignedReview(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cmd("genpkey", "-algorithm", "Ed25519", "-out", "ephemeral")
        pub = self.cmd("pkey", "-in", "ephemeral", "-pubout", "-outform", "DER")
        self.at = "2026-01-02T00:00:00Z"
        self.trust = dict(ed25519=pub[-32:], enabled=True, reviewer="expert", producer="feed",
                          as_of=self.at, expires="2026-01-03T00:00:00Z", revoked_keys=[])
        self.grant = dict(key="a"*64, reviewer="expert", producer="feed", revoked=False,
                          approved_at=self.at, expires_at=self.trust["expires"])
        self.doc = dict(issued=self.at, scope="QuantEdge.individual.research.v1",
                        grants=[self.grant])

    def cmd(self, *args):
        return subprocess.check_output(["openssl", *args], cwd=self.root)

    def verify(self, corrupt=False, **overrides):
        raw = json.dumps(self.doc).encode()
        (self.root / "payload").write_bytes(raw)
        sig = self.cmd("pkeyutl", "-sign", "-rawin", "-inkey", "ephemeral", "-in", "payload")
        op = dict(self.trust, active_sha256=sha256(raw).hexdigest())
        op.update(overrides)
        return verified_lookup(raw, bytes(64) if corrupt else sig, self.at, operator=op)

    def test_exact_lookup(self):
        lookup = self.verify()
        self.assertEqual(lookup("a"*64), self.grant)
        self.assertIsNone(lookup("unknown"))

    def test_untrusted_or_expired(self):
        for args in (dict(corrupt=True), dict(active_sha256="b"*64), dict(enabled=False),
                     dict(expires=self.at), dict(producer=" EXPERT "),
                     dict(revoked_keys=["a"*64]), dict(reviewer="other")):
            with self.assertRaises(ValueError):
                self.verify(**args)

    def test_signed_wrong_scope_or_repeated_grant(self):
        self.doc["grants"].append(self.grant)
        with self.assertRaises(ValueError):
            self.verify()
        self.doc["grants"].pop()
        self.doc["scope"] = "paper"
        with self.assertRaises(ValueError):
            self.verify()

    def test_scope_is_not_interchangeable(self):
        self.doc["scope"]="QuantEdge.settlements.v1"
        with self.assertRaises(ValueError):
            self.verify()
