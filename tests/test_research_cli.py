import unittest
import tempfile
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch
from quantedge.mkd_backtest import Session
from quantedge.research_cli import parse_sessions

class ResearchCLITests(unittest.TestCase):
    def test_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sessions.json"
            path.write_text('[{"day":"2026-11-16","opens_at":"2026-11-16T09:00:00+01:00","cutoff":"2026-11-16T19:00:00+01:00","closes_at":"2026-11-16T17:30:00+01:00"}]')
            sessions = parse_sessions(path)
            self.assertEqual(sessions[0].day.isoformat(), "2026-11-16")
            self.assertIsNotNone(sessions[0].cutoff.utcoffset())
            path.write_text("[]")
            with self.assertRaises(ValueError):
                parse_sessions(path)

    def test_generated_calendar_is_also_used_to_validate_history(self):
        from quantedge.research_cli import main
        day = date(2026, 11, 16)
        opening = datetime(2026, 11, 16, 9, tzinfo=timezone.utc)
        close = datetime(2026, 11, 16, 17, tzinfo=timezone.utc)
        session = Session(day, opening, close, close)
        driver = MagicMock()
        args = ['research', '--instrument-id', 'id', '--provider', 'fixture',
                '--currency', 'EUR', '--history-start', '2026-11-01',
                '--calendar', 'XPAR', '--start', '2026-11-16', '--end', '2026-11-16']
        with patch.object(sys, 'argv', args), patch.dict(sys.modules, {'psycopg': driver}), \
             patch.dict('os.environ', {'MKD_DSN': 'fixture'}), \
             patch('quantedge.calendar.exchange_sessions', return_value=[session]), \
             patch('quantedge.research_cli.run_momentum', side_effect=ValueError('stop before output')) as run:
            with self.assertRaisesRegex(ValueError, 'stop before output'):
                main()
        self.assertEqual(run.call_args.kwargs['calendar_name'], 'XPAR')
        self.assertEqual(run.call_args.kwargs['sizing'], 'signal_close')

    def test_manifest_verification_calendar_is_forwarded(self):
        from quantedge.research_cli import main
        day = date(2026, 11, 16)
        moment = datetime(2026, 11, 16, 17, tzinfo=timezone.utc)
        driver = MagicMock()
        args = ['research', '--instrument-id', 'id', '--provider', 'fixture',
                '--currency', 'USD', '--history-start', '2026-11-01',
                '--sessions', 'fixture.json', '--verify-calendar', 'XNYS']
        with patch.object(sys, 'argv', args), patch.dict(sys.modules, {'psycopg': driver}), \
             patch.dict('os.environ', {'MKD_DSN': 'fixture'}), \
             patch('quantedge.research_cli.parse_sessions', return_value=[Session(day, moment, moment, moment)]), \
             patch('quantedge.research_cli.run_momentum', side_effect=ValueError('stop before output')) as run:
            with self.assertRaisesRegex(ValueError, 'stop before output'):
                main()
        self.assertEqual(run.call_args.kwargs['calendar_name'], 'XNYS')

    def test_generated_calendar_rejects_missing_warmup_history(self):
        from quantedge.research_cli import main
        def session(day):
            opening = datetime(2026, 11, day, 9, tzinfo=timezone.utc)
            close = datetime(2026, 11, day, 17, tzinfo=timezone.utc)
            cutoff = datetime(2026, 11, day, 19, tzinfo=timezone.utc)
            return Session(opening.date(), opening, cutoff, close)
        warmup, current = session(16), session(17)
        driver = MagicMock()
        connection = driver.connect.return_value.__enter__.return_value
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [(current.day, 10, 11, 'EUR', 'valid',
                                         current.closes_at, current.closes_at)]
        args = ['research', '--instrument-id', '00000000-0000-0000-0000-000000000001',
                '--provider', 'fixture', '--currency', 'EUR', '--history-start', '2026-11-16',
                '--calendar', 'XPAR', '--start', '2026-11-17', '--end', '2026-11-17']
        with patch.object(sys, 'argv', args), patch.dict(sys.modules, {'psycopg': driver}), \
             patch.dict('os.environ', {'MKD_DSN': 'fixture'}), \
             patch('quantedge.calendar.exchange_sessions', side_effect=[[current], [warmup, current]]):
            with self.assertRaisesRegex(ValueError, 'incomplete qualified calendar history'):
                main()
