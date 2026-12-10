import unittest
from datetime import date
from unittest.mock import patch
from quantedge.calendar import exchange_sessions

class CalendarTests(unittest.TestCase):
    def test_invalid_range(self):
        with self.assertRaises(ValueError):
            exchange_sessions("XNYS", date(2026,11,20), date(2026,11,19))

    def test_athens_mic_uses_exchange_calendars_alias(self):
        try:
            import exchange_calendars
        except ImportError:
            self.skipTest("exchange_calendars not installed")
        sessions=exchange_sessions("XATH",date(2026,12,8),date(2026,12,8))
        self.assertEqual(len(sessions),1)
        self.assertEqual(sessions[0].day,date(2026,12,8))

    def test_actual_calendar_if_installed(self):
        try:
            import exchange_calendars
        except ImportError:
            self.skipTest("optional exchange_calendars not installed")
        sessions = exchange_sessions("XNYS", date(2026,11,25), date(2026,11,27))
        self.assertEqual([s.day.day for s in sessions], [25,27])
        self.assertEqual(sessions[1].cutoff.hour, 15)

        delayed = exchange_sessions("XNYS", date(2026, 11, 25), date(2026, 11, 25),
                                    publication_delay_minutes=600)
        self.assertEqual(delayed[0].cutoff.date(), date(2026, 11, 26))
