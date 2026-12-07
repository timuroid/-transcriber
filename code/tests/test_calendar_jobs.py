import sys,tempfile,unittest,hashlib
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime,timezone
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from calendar_source import extract_url,fetch_managed_events
from job_store import JobStore

class IntegrationTests(unittest.TestCase):
    def test_managed_calendar_adds_self_organized_meeting_without_inbox_mail(self):
        now=datetime.fromtimestamp(2000000000,timezone.utc)
        item=SimpleNamespace(organizer=SimpleNamespace(email_address='me@example.com'),type='Single',
            is_all_day=False,start=now,end=datetime.fromtimestamp(2000003600,timezone.utc),
            uid='own-meeting',id='ews-id',subject='Test',body='https://dion.vc/event/test',
            location='',is_cancelled=False)
        class Calendar:
            def view(self,**kwargs):return [item]
        account=SimpleNamespace(primary_smtp_address='me@example.com',calendar=Calendar())
        events=fetch_managed_events(account,'mailbox','project',now=now)
        self.assertEqual(len(events),1)
        with tempfile.TemporaryDirectory() as tmp:
            store=JobStore(Path(tmp)/'jobs.db')
            store.apply_calendar_snapshot('mailbox',events,now=now.timestamp()-1)
            store.apply_calendar_snapshot('mailbox',events,now=now.timestamp()-1)
            self.assertEqual(len(store.list()),1)
            self.assertEqual(store.get(events[0]['id'])['state'],'scheduled')
            store.set_decision(events[0]['id'],'rejected')
            store.apply_calendar_snapshot('mailbox',events,now=now.timestamp()-1)
            self.assertEqual(store.get(events[0]['id'])['state'],'rejected')
            item.body='No meeting link'
            no_link=fetch_managed_events(account,'mailbox','project',now=now)
            self.assertIsNone(no_link[0]['url'])
            store.set_decision(events[0]['id'],'accepted')
            store.apply_calendar_snapshot('mailbox',no_link,now=now.timestamp()-1)
            self.assertEqual(store.get(events[0]['id'])['state'],'missing_link')
            item.organizer.email_address='other@example.com'
            external = fetch_managed_events(account, 'mailbox', 'project', now=now)
            self.assertFalse(external[0]['self_organized'])
            store.apply_calendar_snapshot('mailbox', external, now=now.timestamp()-1)
            self.assertEqual(store.get(events[0]['id'])['state'], 'cancelled')

    def test_calendar_supplies_missing_webex_link_for_existing_invitation(self):
        start = 2000000000
        now = datetime.fromtimestamp(start, timezone.utc)
        webex = 'https://example.webex.com/j.php?MTID=example'
        appointment = SimpleNamespace(
            organizer=SimpleNamespace(email_address='organizer@example.com'),
            type='Single', is_all_day=False, start=now,
            end=datetime.fromtimestamp(start + 3600, timezone.utc), uid='webex-uid',
            id='ews-id', subject='Calendar title', body=webex, location='', is_cancelled=False,
        )
        account = SimpleNamespace(primary_smtp_address='me@example.com',
                                  calendar=SimpleNamespace(view=lambda **kwargs: [appointment]))
        snapshot = fetch_managed_events(account, 'mailbox', 'project', now=now)
        mail = snapshot[0] | {'source': 'mail', 'subject': 'Inbox title', 'revision': [1, 1]}
        key = mail['id']
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / 'jobs.db')
            store.apply_calendar_snapshot('mailbox', snapshot, now=start-1)
            self.assertEqual(store.list(), [])
            store.apply_mail('original', [mail], 'processed')
            store.apply_mail('update', [mail | {'url': None, 'revision': [2, 2]}], 'processed')
            self.assertEqual(store.get(key)['state'], 'missing_link')

            other_slot = [snapshot[0] | {'end': start + 7200}]
            store.apply_calendar_snapshot('mailbox', other_slot, now=start-1)
            self.assertEqual(store.get(key)['state'], 'missing_link')
            store.apply_calendar_snapshot('mailbox', snapshot, now=start+3600)
            self.assertEqual(store.get(key)['state'], 'missing_link')

            store.apply_calendar_snapshot('mailbox', snapshot, now=start-1)
            store.apply_calendar_snapshot('mailbox', snapshot, now=start-1)
            job = store.get(key)
            self.assertEqual(len(store.list()), 1)
            self.assertEqual(job['state'], 'scheduled')
            self.assertEqual(job['event']['url'], webex)
            self.assertEqual(job['event']['subject'], 'Inbox title')
            self.assertEqual(job['event']['revision'], [2, 2])
            self.assertEqual(job['event']['source'], 'mail')

            store.apply_calendar_snapshot('mailbox', [], now=start-1)
            self.assertEqual(store.get(key)['state'], 'missing_link')
            store.set_decision(key, 'rejected')
            store.apply_calendar_snapshot('mailbox', snapshot, now=start-1)
            self.assertEqual(store.get(key)['state'], 'rejected')
            store.set_decision(key, 'accepted')
            store.apply_mail('cancel', [mail | {'cancelled': True, 'revision': [3, 3]}], 'processed')
            store.apply_calendar_snapshot('mailbox', snapshot, now=start-1)
            self.assertEqual(store.get(key)['state'], 'cancelled')

    def test_mail_supersedes_calendar_and_calendar_removal_cancels(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=JobStore(Path(tmp)/'jobs.db')
            uid='same';identity=hashlib.sha256(b'mailbox:same:single').hexdigest()[:24]
            start=2000000000
            key=hashlib.sha256(f'mail:{identity}:{start}'.encode()).hexdigest()[:24]
            event={'id':key,'uid':uid,'mail_identity':identity,'source':'calendar','subject':'Test',
                   'url':'https://dion.vc/event/test','start':start,'end':start+3600,
                   'cancelled':False,'mailbox_id':'mailbox','project_id':'project'}
            store.apply_calendar_snapshot('mailbox',[event],now=start-100)
            store.apply_mail('one',[event|{'source':'mail','revision':[1,1]}],'processed')
            store.apply_calendar_snapshot('mailbox',[event|{'subject':'Old calendar title'}],now=start-100)
            self.assertEqual(store.get(key)['event']['source'],'mail')
            self.assertEqual(len(store.list()),1)
            store.apply_mail('cancel',[event|{'source':'mail','revision':[2,2],'cancelled':True}],'processed')
            store.apply_calendar_snapshot('mailbox',[event],now=start-100)
            self.assertEqual(store.get(key)['state'],'cancelled')

    def test_removed_calendar_meeting_is_cancelled(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=JobStore(Path(tmp)/'jobs.db')
            event={'id':'own','uid':'own','mail_identity':'own','source':'calendar','subject':'Test',
                   'url':'https://dion.vc/event/test','start':2000000000,'end':2000003600,
                   'cancelled':False,'mailbox_id':'mailbox','project_id':'project'}
            store.apply_calendar_snapshot('mailbox',[event],now=1999999999)
            store.apply_calendar_snapshot('mailbox',[],now=1999999999)
            self.assertEqual(store.get('own')['state'],'cancelled')

    def test_cancelled_calendar_meeting_is_cancelled(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=JobStore(Path(tmp)/'jobs.db')
            event={'id':'own','uid':'own','mail_identity':'own','source':'calendar','subject':'Test',
                   'url':'https://dion.vc/event/test','start':2000000000,'end':2000003600,
                   'cancelled':False,'mailbox_id':'mailbox','project_id':'project'}
            store.apply_calendar_snapshot('mailbox',[event],now=1999999999)
            store.apply_calendar_snapshot('mailbox',[event|{'cancelled':True}],now=1999999999)
            self.assertEqual(store.get('own')['state'],'cancelled')

    def test_html_invitation_and_nonmeeting_links(self):
        self.assertEqual(extract_url('<a href="https://example.com/">x</a><a href="https://dion.vc/event/test?x=1&amp;y=2">meet</a>'), 'https://dion.vc/event/test?x=1&y=2')
        self.assertIsNone(extract_url('https://dion.vc.attacker.example/event/test'))
        self.assertEqual(extract_url('Join https://us02web.zoom.us/j/123456789?pwd=abc'),
                         'https://us02web.zoom.us/j/123456789?pwd=abc')
        self.assertEqual(extract_url('https://example.webex.com/meet/synthetic-host'),
                         'https://example.webex.com/meet/synthetic-host')
        self.assertEqual(extract_url('https://telemost.yandex.ru/j/40043203930279'),
                         'https://telemost.yandex.ru/j/40043203930279')

    def test_duplicate_occurrence_reschedule_and_recurrence(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=JobStore(Path(tmp)/'jobs.db')
            e={'id':'first','uid':'series','item_id':'occurrence-one','start':100,'end':200,'cancelled':False}
            s.upsert(e);self.assertTrue(s.claim('first'));s.upsert(e);self.assertFalse(s.claim('first'))
            s.update('first','scheduled')
            s.upsert(e|{'id':'second','start':150})
            self.assertEqual(s.get('first')['state'],'cancelled')
            s.upsert(e|{'id':'recurring','item_id':'occurrence-two','start':300})
            self.assertEqual(s.get('second')['state'],'scheduled')
            s.upsert(e|{'id':'second','start':150,'cancelled':True})
            self.assertEqual(s.get('second')['state'],'cancelled')

if __name__=='__main__':unittest.main()
