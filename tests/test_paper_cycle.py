import unittest
from unittest.mock import MagicMock
from uuid import uuid4
from quantedge.paper_cycle import run_cycle

class CycleTests(unittest.TestCase):
    def test_disabled_cycle_has_no_database_effect(self):
        mkd,paper=MagicMock(),MagicMock()
        with self.assertRaises(ValueError):
            run_cycle(mkd,paper,{},[],{},as_of=None,fx_provider="test")
        paper.transaction.assert_not_called()
        mkd.cursor.assert_not_called()

    def test_unverified_research_report_has_no_database_effect(self):
        mkd, paper = MagicMock(), MagicMock()
        key = str(uuid4())
        report = {"source": "MKD_MIXED_RESEARCH", "rejected": [],
                  "ranked": [dict(instrument_id=key, currency="EUR", momentum=1, close=10)]}
        with self.assertRaisesRegex(ValueError, "qualified history"):
            run_cycle(mkd, paper, report, [key], {}, as_of=None, fx_provider="test",
                      authorized=True, universe_verified=True)
        paper.transaction.assert_not_called()
        mkd.cursor.assert_not_called()
