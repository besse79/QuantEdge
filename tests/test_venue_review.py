import unittest
from quantedge.v2.venue_review import partition


class VenueReview(unittest.TestCase):
    def test_quality_and_closures_are_separate(self):
        r = partition({1, 2, 3, 4}, {1, 3, 4, 5}, [
            dict(day=1, quality_status="valid"), dict(day=3, quality_status="staged_unverified"),
            dict(day=5, quality_status="valid")])
        self.assertEqual((r["observed"], r["validated"]), (2, 1))
        self.assertEqual(r["missing"], ["4"])
        self.assertEqual(r["source_closed"], ["2"])

    def test_duplicate_or_foreign_session_fails(self):
        bar = dict(day=1, quality_status="valid")
        for native, rows in [({1}, [bar, bar]), ({2}, [bar])]:
            with self.assertRaises(ValueError):
                partition({1}, native, rows)
