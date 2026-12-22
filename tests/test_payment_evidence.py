from datetime import datetime, timezone
from hashlib import sha256
import unittest

from quantedge.v2.payment_evidence import shell_election, ecb_usd_reference


class Elections(unittest.TestCase):
    def test_exact_fixing_only(self):
        blob = b'<root><c time="2025-06-05"><d currency="USD" rate="1.02"/></c></root>'
        self.assertEqual(ecb_usd_reference(blob, "2025-06-05"), "1.02")
        with self.assertRaises(ValueError):
            ecb_usd_reference(blob, "2025-06-06")

    def test_election_is_not_settlement(self):
        blob = ('"US$0.30,&nbsp;€0.25 or 25p per ordinary share '
                'three dealing days from June 2 to June 4, 2025 payable on June 12, 2025"').encode()
        args = dict(url="https://www.shell.com/investors/election.html",
                    observed_at=datetime.now(timezone.utc).isoformat(),
                    expected_digest=sha256(blob).hexdigest(), usd="0.30", ex_day="2025-05-21")
        r = shell_election(blob, **args)
        self.assertFalse(r["payment_confirmed"])
        self.assertFalse(r["paper_eligible"])
        for change in (dict(usd="0.31"), dict(ex_day="2025-02-01"),
                       dict(expected_digest=""), dict(url="https://example.org")):
            with self.assertRaises(ValueError):
                shell_election(blob, **dict(args, **change))
