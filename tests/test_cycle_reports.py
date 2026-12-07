import unittest
from uuid import uuid4

from quantedge.scanner import merge_qualified_reports
from quantedge.qualification import qualify


class CycleReportTests(unittest.TestCase):
    def row(self, momentum):
        return dict(instrument_id=str(uuid4()), provider="yahoo", currency="EUR",
                    momentum=momentum, close=10, research_candidate=True,
                    paper_eligible=False)

    def test_combined_reports_remain_qualified_and_ranked(self):
        low, high = self.row(0.1), self.row(0.8)
        reports = [dict(source="MKD_QUALIFIED_HISTORY", ranked=[low], rejected=[]),
                   dict(source="MKD_QUALIFIED_HISTORY", ranked=[high], rejected=[])]
        combined = merge_qualified_reports(reports)
        qualified = qualify(combined, [low["instrument_id"], high["instrument_id"]],
                            universe_verified=True)
        self.assertEqual([r["instrument_id"] for r in qualified],
                         [high["instrument_id"], low["instrument_id"]])
        self.assertTrue(all(r["paper_eligible"] for r in qualified))
        self.assertFalse(low["paper_eligible"])

    def test_research_source_cannot_be_promoted(self):
        report = dict(source="MKD_MIXED_RESEARCH", ranked=[self.row(1)], rejected=[])
        with self.assertRaisesRegex(ValueError, "qualified history"):
            merge_qualified_reports([report])

    def test_rejections_remain_blocking(self):
        row = self.row(1)
        reports = [dict(source="MKD_QUALIFIED_HISTORY", ranked=[row],
                        rejected=[dict(instrument_id=str(uuid4()))])]
        with self.assertRaisesRegex(ValueError, "incomplete"):
            qualify(merge_qualified_reports(reports), [row["instrument_id"]],
                    universe_verified=True)
