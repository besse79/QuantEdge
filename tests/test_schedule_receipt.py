from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from quantedge.v2.receipt import read_manifest, claim


class SchedulingTests(TestCase):
    def test_manifest_read_once(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "manifest"
            path.write_bytes(b'{"a":1}')
            digest = sha256(path.read_bytes()).hexdigest()
            self.assertEqual(read_manifest(path, digest), {"a":1})
            path.write_bytes(b'{"a":2}')
            self.assertRaises(ValueError, read_manifest, path, digest)
            path.write_bytes(b'{"a":2,"a":3}')
            self.assertRaises(ValueError, read_manifest, path)

    def test_modified_claim(self):
        state = dict(execution_day="2025-01-02", started_at="2025-01-02T13:00:00Z",
                     manifest_sha256="b"*64, mkd_report_sha256="c"*64, execution_authorized=False)
        self.assertNotEqual(claim(state), claim(dict(state,manifest_sha256="a"*64)))
        self.assertRaises(ValueError, claim, dict(state, execution_day="2025-01-01"))
        self.assertRaises(ValueError, claim, dict(state, execution_authorized=True))

    def test_partial_evidence_cannot_enable_schedule(self):
        from scripts.preflight import readiness
        blockers = readiness(dict(global_blocks=["RANK_UNCERTAIN"],
                                  exclusions={"SOURCE_NOT_APPROVED": 1}, individual=0,
                                  state="UNIVERSE_INSUFFICIENT"))
        self.assertIn("RANK_UNCERTAIN", blockers)
        self.assertIn("SOURCE_NOT_APPROVED", blockers)
        self.assertIn("NO_INDEPENDENT_OUT_OF_SAMPLE_APPROVAL", blockers)
        self.assertIn("NO_PAPER_ADMISSION", blockers)
