import unittest
from uuid import uuid4
from quantedge.qualification import qualify

class QualificationTests(unittest.TestCase):
    def test_complete_universe(self):
        key=str(uuid4())
        report={"source":"MKD_QUALIFIED_HISTORY","ranked":[dict(instrument_id=key,currency="EUR",momentum=.1,close=10)],"rejected":[]}
        with self.assertRaises(ValueError):
            qualify(report,[key])
        with self.assertRaises(ValueError):
            qualify(report,[key,str(uuid4())],universe_verified=True)
        self.assertTrue(qualify(report,[key],universe_verified=True)[0]["paper_eligible"])

    def test_research_or_unspecified_source_cannot_be_promoted(self):
        key = str(uuid4())
        report = {"ranked": [dict(instrument_id=key, currency="EUR", momentum=.1, close=10)], "rejected": []}
        for source in (None, "MKD_MIXED_RESEARCH"):
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, "qualified history"):
                qualify(dict(report, source=source), [key], universe_verified=True)
