import unittest
from uuid import uuid4
from quantedge.qualification import qualify

class QualificationTests(unittest.TestCase):
    def test_complete_universe(self):
        key=str(uuid4())
        report={"source":"MKD_QUALIFIED_HISTORY","ranked":[dict(instrument_id=key,currency="EUR",momentum=.1,close=10,research_candidate=True)],"rejected":[]}
        with self.assertRaises(ValueError):
            qualify(report,[key])
        with self.assertRaises(ValueError):
            qualify(report,[key,str(uuid4())],universe_verified=True)
        self.assertTrue(qualify(report,[key],universe_verified=True)[0]["paper_eligible"])

    def test_rejects_missing_or_inconsistent_candidate_signal(self):
        key = str(uuid4())
        row = dict(instrument_id=key, currency="EUR", momentum=-0.1, close=10)
        for candidate in (row, dict(row, research_candidate=True),
                          dict(row, research_candidate=0)):
            report = dict(source="MKD_QUALIFIED_HISTORY", ranked=[candidate], rejected=[])
            with self.subTest(candidate=candidate), self.assertRaisesRegex(ValueError, "candidate signal"):
                qualify(report, [key], universe_verified=True)

    def test_research_or_unspecified_source_cannot_be_promoted(self):
        key = str(uuid4())
        report = {"ranked": [dict(instrument_id=key, currency="EUR", momentum=.1, close=10)], "rejected": []}
        for source in (None, "MKD_MIXED_RESEARCH"):
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, "qualified history"):
                qualify(dict(report, source=source), [key], universe_verified=True)
