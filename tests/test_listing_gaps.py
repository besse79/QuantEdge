from datetime import datetime, timezone
from pathlib import Path
import tempfile
import hashlib
import unittest
import json

from quantedge.v2.listings import reconcile, read


class Gaps(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.doc = dict(assembled_at=self.now.isoformat(), as_of='2026-01-01', membership_verified=False,
                        observed_only=True, provenance={'mkd': dict(retrieved_utc=self.now.isoformat())},
                        markets=dict(SP500=[dict(symbol='A', mic='XNYS', issuer='One', currency='USD',
                                                 spy_proxy=True, wiki=True, dataset=True)],
                                     EURONEXT=[dict(symbol='B.MI', mic='MTAA', issuer='Two',
                                                    isin='IT0123456789', currency='EUR')]))
        self.ids = [('B.MI', 'EUR', 'XMIL', 'stock', 'active', self.now, None, 'id')]
        self.raw = [['/equities/IT0123456789-MTAA', 'IT0123456789', 'B', '', 'EUR 10']]

    def review(self):
        return reconcile(self.doc, self.ids, ['XNYS'], self.raw)

    def test_denominators(self):
        d = self.review()
        self.assertEqual(d['summary']['EURONEXT']['reasons'], {'other_market': 1})
        self.assertEqual(d['summary']['SP500']['reasons'], {'no_symbol': 1})
        self.assertEqual(d['no_calendar'], 1)
        self.assertFalse(d['membership_verified'] or d['execution_authorized'])

    def test_ambiguity_and_history(self):
        self.ids.append(('A', 'USD', 'XNYS', 'stock', 'inactive', self.now, self.now, '1'))
        self.assertEqual(self.review()['rows'][0]['reason'], 'outside_validity')
        self.ids.append(('A', 'USD', 'XNYS', 'etf', 'active', self.now, None, '2'))
        self.assertEqual(self.review()['rows'][0]['reason'], 'non_equity')
        self.ids.append(self.ids[-1])
        self.assertEqual(self.review()['rows'][0]['reason'], 'ambiguous')

    def test_no_alias(self):
        self.doc['markets']['EURONEXT'][0]['mkd_candidate'] = 'id'
        with self.assertRaises(ValueError):
            self.review()

    def test_duplicates(self):
        self.raw *= 2
        with self.assertRaises(ValueError):
            self.review()

    def test_digest(self):
        d = self.review()
        d['checked_at'] = datetime.now(timezone.utc).isoformat()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            raw = json.dumps(d).encode()
            digest = hashlib.sha256(raw).hexdigest()
            (root/'current.sha256').write_text(digest)
            path = root/(digest+'.json')
            path.write_bytes(raw)
            self.assertNotIn('rows', read(root, False))
            self.assertEqual(len(read(root, True)['rows']), 2)
            path.write_bytes(raw + b' ')
            with self.assertRaises(ValueError):
                read(root, True)
