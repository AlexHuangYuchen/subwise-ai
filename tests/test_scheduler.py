"""Automatic reminder schedule: when it runs, and that failures do not stop it."""
import tests.context  # noqa: F401
import os
import unittest
from datetime import datetime
from unittest.mock import patch

import reminder_scheduler as rs
import send_reminders


def at(hour, day=1): return datetime(2027, 1, day, hour, 5, tzinfo=send_reminders.TAIPEI)


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        p = patch('builtins.print'); p.start(); self.addCleanup(p.stop)

    def test_runs_from_nine_once_per_hour_and_again_next_day(self):
        with patch.object(send_reminders, 'main') as main:
            slot = None
            for now, calls in [(at(8), 0), (at(9), 1), (at(9), 1), (at(10), 2), (at(8, 2), 2), (at(9, 2), 3)]:
                slot = rs.tick(slot, 9, now)
                self.assertEqual(main.call_count, calls, now)

    def test_error_does_not_stop_later_checks(self):
        with patch.object(send_reminders, 'main', side_effect=[RuntimeError(), None]) as main:
            rs.tick(rs.tick(None, 9, at(9)), 9, at(10))
        self.assertEqual(main.call_count, 2)

    def test_not_started_without_gmail(self):
        with patch.object(send_reminders, 'GMAIL_USER', ''), patch.object(rs.threading, 'Thread') as thread:
            self.assertFalse(rs.start())
        thread.assert_not_called()

    def test_started_with_gmail(self):
        with patch.object(send_reminders, 'GMAIL_USER', 'x'), patch.object(send_reminders, 'GMAIL_PASSWORD', 'x'), \
                patch.object(rs.threading, 'Thread') as thread:
            self.assertTrue(rs.start())
        thread.return_value.start.assert_called_once()

    def test_invalid_hour_uses_nine(self):
        for value, want in [('7', 7), ('24', 9), ('abc', 9)]:
            with self.subTest(value), patch.dict(os.environ, {'REMINDER_HOUR': value}):
                self.assertEqual(rs.reminder_hour(), want)


if __name__ == '__main__':
    unittest.main()
