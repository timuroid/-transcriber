import os
import re
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import admin_server
from job_store import JobStore
from mailbox_store import MailboxStore
from user_store import UserStore


class InterfaceV2Tests(unittest.TestCase):
    def test_multiple_mailboxes_keep_context_and_foreign_meeting_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            env={'USER_STORE_PATH':str(root/'users.db')}
            boxes=MailboxStore(root/'mailboxes.db',root/'mailboxes.key')
            jobs=JobStore(root/'jobs.db')
            with patch.dict(os.environ,env), \
                 patch.object(admin_server,'MailboxStore',lambda:boxes), \
                 patch.object(admin_server,'JobStore',lambda:jobs), \
                 patch.object(admin_server,'DATA',root):
                users=UserStore()
                alice=users.create('alice','Алиса','secure-password-a','user')
                bob=users.create('bob','Борис','secure-password-b','user')
                a1=boxes.add('alice-one@example.com','CORP\\alice','mail-a',
                             'https://example.com/EWS','project-a1',alice['id'])
                a2=boxes.add('alice-two@example.com','CORP\\alice','mail-a',
                             'https://example.com/EWS','project-a2',alice['id'])
                b=boxes.add('bob@example.com','CORP\\bob','mail-b',
                            'https://example.com/EWS','project-b',bob['id'])
                start=datetime.now(admin_server.MOSCOW)+timedelta(minutes=30)
                end=start+timedelta(hours=1)
                with TestClient(admin_server.app,follow_redirects=False) as client:
                    client.post('/login',data={'username':'alice','password':'secure-password-a'})
                    csrf=re.search(r'name="csrf" value="([^"]+)"',client.get('/').text).group(1)
                    payload={'csrf':csrf,'subject':'Выбранный ящик','url':'https://dion.vc/event/selection-test',
                             'start':start.strftime('%Y-%m-%dT%H:%M'),'end':end.strftime('%Y-%m-%dT%H:%M')}
                    self.assertEqual(client.post('/meetings/manual',data={**payload,'mailbox_id':a2['id']}).status_code,303)
                    job=jobs.list()[0]
                    self.assertEqual(job['event']['mailbox_id'],a2['id'])
                    page=client.get('/?mailbox='+a2['id']+'&source=manual').text
                    self.assertIn('К ящику',page)
                    self.assertIn('alice-two@example.com',page)
                    self.assertNotIn('bob@example.com',page)
                    self.assertIn('source=manual',page)
                    changed=client.post('/meetings/'+job['id']+'/decision?mailbox='+a2['id']+'&source=manual',
                                        data={'csrf':csrf,'decision':'rejected'})
                    self.assertEqual(changed.headers['location'],'/?mailbox='+a2['id']+'&source=manual')
                    self.assertEqual(jobs.get(job['id'])['decision'],'rejected')
                    other=client.post('/meetings/manual',data={**payload,'mailbox_id':b['id']})
                    self.assertEqual(other.status_code,404)
                    self.assertEqual(client.post('/meetings/'+job['id']+'/decision',
                                                 data={'csrf':'invalid','decision':'accepted'}).status_code,403)

    def test_manual_invitation_filters_transcript_and_owner_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {'ADMIN_USERNAME': 'operator', 'ADMIN_PASSWORD': 'operator-secret',
                   'USER_STORE_PATH': str(root/'users.db')}
            boxes = MailboxStore(root/'mailboxes.db', root/'mailboxes.key')
            jobs = JobStore(root/'jobs.db')
            with patch.dict(os.environ, env), \
                 patch.object(admin_server, 'MailboxStore', lambda: boxes), \
                 patch.object(admin_server, 'JobStore', lambda: jobs), \
                 patch.object(admin_server, 'DATA', root):
                users = UserStore()
                alice = users.create('alice', 'Алиса', 'secure-password-a', 'user')
                bob = users.create('bob', 'Борис', 'secure-password-b', 'user')
                a = boxes.add('alice@example.com', 'CORP\\alice', 'mail-a',
                              'https://example.com/EWS', 'project-a', alice['id'])
                b = boxes.add('bob@example.com', 'CORP\\bob', 'mail-b',
                              'https://example.com/EWS', 'project-b', bob['id'])
                start = datetime.now(admin_server.MOSCOW) + timedelta(minutes=30)
                end = start + timedelta(hours=1)
                payload = {'subject': 'Ручной созвон', 'url': 'https://dion.vc/event/manual-test',
                           'start': start.strftime('%Y-%m-%dT%H:%M'),
                           'end': end.strftime('%Y-%m-%dT%H:%M')}
                with TestClient(admin_server.app, follow_redirects=False) as client:
                    self.assertEqual(client.post('/login', data={'username': 'alice', 'password': 'secure-password-a'}).status_code, 303)
                    dashboard = client.get('/').text
                    csrf = re.search(r'name="csrf" value="([^"]+)"', dashboard).group(1)
                    self.assertIn('id="info-dialog"', dashboard)
                    self.assertIn('id="manual-dialog"', dashboard)
                    self.assertIn('data-modal-open="manual-dialog"', dashboard)
                    self.assertIn('href="/mailboxes"', dashboard)
                    self.assertNotIn('К ящику', dashboard)
                    self.assertNotIn('Адрес коннектора', dashboard)
                    self.assertIn('alice@example.com', client.get('/mailboxes').text)
                    self.assertNotIn('bob@example.com', client.get('/mailboxes').text)
                    invalid = client.post('/meetings/manual',
                                          data={'csrf': csrf, 'mailbox_id': a['id'], **payload, 'url': 'https://evil.example/event/x'})
                    self.assertEqual(invalid.status_code, 200)
                    self.assertIn('нет сценария входа', invalid.text)
                    self.assertIn('data-auto-open', invalid.text)
                    self.assertEqual(jobs.list(), [])
                    created = client.post('/meetings/manual', data={'csrf': csrf, 'mailbox_id': a['id'], **payload})
                    self.assertEqual(created.status_code, 303)
                    self.assertEqual(len(jobs.list()), 1)
                    duplicate = client.post('/meetings/manual', data={'csrf': csrf, 'mailbox_id': a['id'], **payload})
                    self.assertEqual(duplicate.status_code, 200)
                    self.assertIn('уже добавлена', duplicate.text)
                    self.assertEqual(len(jobs.list()), 1)
                    job = jobs.list()[0]
                    self.assertEqual(job['event']['source'], 'manual')
                    self.assertEqual(job['event']['project_id'], 'project-a')
                    self.assertIn('Ручной созвон', client.get('/?source=manual').text)
                    self.assertIn('data-modal-open="manual-dialog"', client.get('/').text)
                    self.assertIn(f'/meetings/{job["id"]}/decision', client.get('/').text)
                    self.assertEqual(client.post(f'/meetings/{job["id"]}/decision',
                                                 data={'csrf': csrf, 'decision': 'rejected'}).status_code, 303)
                    self.assertEqual(jobs.get(job['id'])['decision'], 'rejected')
                    self.assertIn('Принять', client.get('/').text)
                    self.assertEqual(client.post(f'/meetings/{job["id"]}/decision',
                                                 data={'csrf': csrf, 'decision': 'accepted'}).status_code, 303)
                    self.assertEqual(jobs.get(job['id'])['decision'], 'accepted')
                    self.assertNotIn('Ручной созвон', client.get('/?source=mail').text)
                    self.assertNotIn('bob@example.com', client.get('/').text)
                    self.assertIn('alice@example.com', client.get('/search').text)
                    self.assertNotIn('bob@example.com', client.get('/search').text)
                    self.assertEqual(client.get(f'/users/{alice["id"]}').status_code, 403)
                    self.assertEqual(client.post('/meetings/manual',
                                                 data={'csrf': csrf, 'mailbox_id': b['id'], **payload}).status_code, 404)
                    transcript=root/job['id']/f"meeting-{job['id']}.md"
                    transcript.parent.mkdir()
                    transcript.write_text('Участник 1: <script>bad()</script>', encoding='utf-8')
                    jobs.update(job['id'], 'indexed')
                    page=client.get(f'/mailboxes/{a["id"]}/meetings/{job["id"]}/transcript')
                    self.assertEqual(page.status_code, 200)
                    self.assertIn('&lt;script&gt;', page.text)
                    self.assertNotIn('<script>bad()', page.text)
                    self.assertEqual(client.get(f'/mailboxes/{b["id"]}/meetings/{job["id"]}/transcript').status_code, 404)
                with TestClient(admin_server.app, follow_redirects=False) as client:
                    client.post('/login', data={'username': 'operator', 'password': 'operator-secret'})
                    self.assertNotIn('Подключить почту', client.get('/').text)
                    self.assertIn(f'/mailboxes/{a["id"]}', client.get('/mailboxes').text)
                    user_page=client.get(f'/users/{alice["id"]}').text
                    self.assertIn('Подключить почту', user_page)
                    self.assertIn('Обновить подключение', user_page)
                    users_page=client.get('/users').text
                    self.assertIn('data-modal-open="create-user-dialog"', users_page)
                    self.assertIn('id="create-user-dialog"', users_page)
                    self.assertNotIn('form-surface', users_page)
                    admin_csrf=re.search(r'name="csrf" value="([^"]+)"',users_page).group(1)
                    duplicate_user=client.post('/users',data={'csrf':admin_csrf,'login':'alice',
                        'display_name':'Другой человек','password':'secure-password-c','role':'user'})
                    self.assertEqual(duplicate_user.status_code,200)
                    self.assertIn('Такой логин уже занят',duplicate_user.text)
                    self.assertIn('id="create-user-dialog"',duplicate_user.text)
                    self.assertIn('data-auto-open',duplicate_user.text)
                    self.assertNotIn('secure-password-c',duplicate_user.text)


if __name__ == '__main__':
    unittest.main()
