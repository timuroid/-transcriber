import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from email.message import EmailMessage
from types import SimpleNamespace
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from icalendar import Calendar, Event
from mail_source import parse_invitation, invitation_contents, sync_inbox
from exchangelib.items import MeetingRequest
from job_store import JobStore


def invitation(sequence=0, method='REQUEST', start=2000000000, uid='test', occurrence=None, recurring=False, url=True):
    calendar = Calendar()
    calendar.add('method', method)
    event = Event()
    event.add('uid', uid)
    event.add('sequence', sequence)
    event.add('dtstamp', datetime.fromtimestamp(1900000000+sequence, timezone.utc))
    if start:
        event.add('dtstart', datetime.fromtimestamp(start, timezone.utc))
        event.add('dtend', datetime.fromtimestamp(start+180, timezone.utc))
    event.add('summary', '[DION TEST] Test')
    if url:
        event.add('url', 'https://dion.vc/event/synthetic-test-room')
    if occurrence:
        event.add('recurrence-id', datetime.fromtimestamp(occurrence, timezone.utc))
    if recurring:
        event.add('rrule', {'freq': 'weekly'})
    calendar.add_component(event)
    return calendar.to_ical()


class MailTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {'MEETING_URL_ALLOWLIST': 'https://dion.vc/event/synthetic-test-room', 'MEETING_TEST_SUBJECT_PREFIX': '[DION TEST]'})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def parse(self, **kwargs):
        return parse_invitation(invitation(**kwargs), '[DION TEST] Test', '', 1900000000)

    def test_email_creates_one_job_even_after_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'jobs.db'
            store = JobStore(path)
            event = self.parse()[0]
            store.apply_mail('message', [event], 'processed')
            self.assertTrue(store.claim(event['id']))
            store = JobStore(path)
            store.apply_mail('message', [event], 'processed')
            self.assertTrue(store.mail_seen('message'))
            self.assertEqual(len(store.list()), 1)
            self.assertEqual(store.get(event['id'])['state'], 'joining')

    def test_move_cancel_and_stale_mail(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp)/'jobs.db')
            first = self.parse()[0]
            second = self.parse(sequence=1, start=2000000600)[0]
            store.apply_mail('first', [first], 'processed')
            store.apply_mail('second', [second], 'processed')
            self.assertEqual(store.get(first['id'])['stop_reason'], 'rescheduled')
            # Cancellation often contains no link or date.
            store.apply_mail('cancel', self.parse(sequence=2, method='CANCEL', start=None, url=False), 'processed')
            self.assertEqual(store.get(second['id'])['state'], 'cancelled')
            store.apply_mail('late-old-copy', [second], 'processed')
            self.assertEqual(store.get(second['id'])['state'], 'cancelled')

    def test_cancel_before_invitation_is_a_tombstone(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp)/'jobs.db')
            store.apply_mail('cancel', self.parse(sequence=1, method='CANCEL'), 'processed')
            store.apply_mail('late', self.parse(), 'processed')
            self.assertEqual(store.list(), [])

    def test_new_invitation_restores_cancelled_time_without_reusing_worker(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp)/'jobs.db')
            first = self.parse()[0]
            store.apply_mail('first', [first], 'processed')
            store.claim(first['id'])
            store.apply_mail('cancel', self.parse(sequence=1, method='CANCEL'), 'processed')
            store.apply_mail('restore', self.parse(sequence=2), 'processed')
            self.assertEqual(store.get(first['id'])['state'], 'cancelled')
            new = next(j for j in store.list() if j['state'] == 'scheduled')
            self.assertNotEqual(new['id'], first['id'])
            store.apply_mail('title-update', self.parse(sequence=3), 'processed')
            self.assertEqual(len([j for j in store.list() if j['state'] == 'scheduled']), 1)

    def test_occurrence_update_preserves_other_occurrences(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp)/'jobs.db')
            first = self.parse(occurrence=2000000000)[0]
            second = self.parse(occurrence=2001000000, start=2001000000)[0]
            store.apply_mail('one', [first], 'processed')
            store.apply_mail('two', [second], 'processed')
            store.apply_mail('cancel-one', self.parse(sequence=1, method='CANCEL', occurrence=2000000000), 'processed')
            self.assertEqual(store.get(first['id'])['state'], 'cancelled')
            self.assertEqual(store.get(second['id'])['state'], 'scheduled')

    def test_missing_time_series_and_unsupported_url(self):
        with self.assertRaises(ValueError):
            self.parse(start=None)
        with self.assertRaises(ValueError):
            self.parse(recurring=True)
        self.assertEqual(self.parse(url=False), [])
        self.assertEqual(parse_invitation(invitation().replace(b'https://dion.vc/event/synthetic-test-room', b'https://other.example/meet'), '[DION TEST] Test', '', 1900000000), [])

    def test_exchange_native_request_extracts_mime_calendar(self):
        message = EmailMessage()
        message.set_content('Invitation')
        message.add_attachment(invitation(), maintype='text', subtype='calendar')
        item = MeetingRequest(mime_content=message.as_bytes())
        contents = list(invitation_contents(item))
        self.assertEqual(self.parse()[0], parse_invitation(contents[0], '[DION TEST] Test', '', 1900000000)[0])

    def test_inbox_source_never_reads_calendar_or_changes_message(self):
        from unittest.mock import MagicMock
        inbox = MagicMock()
        item = SimpleNamespace(id='message', changekey='one', attachments=[], subject='[DION TEST] No time', body='https://dion.vc/event/synthetic-test-room', datetime_received=datetime.now(timezone.utc))
        inbox.filter.return_value.filter.return_value.only.return_value.order_by.return_value = [item]
        # No calendar attribute: attempting to access it fails this test.
        account = SimpleNamespace(inbox=inbox, fetch=MagicMock(side_effect=lambda **kwargs: iter([item])))
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp)/'jobs.db')
            result = sync_inbox(account, store)
            self.assertEqual(result['skipped_messages'], 1)
            self.assertEqual(store.list(), [])
            self.assertTrue(store.mail_seen('legacy:message:one'))
            sync_inbox(account, store)
            account.fetch.assert_called_once_with(ids=[item], only_fields=['subject', 'datetime_received', 'body', 'attachments'])


if __name__ == '__main__':
    unittest.main()
