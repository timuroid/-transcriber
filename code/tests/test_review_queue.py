import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from starlette.testclient import TestClient
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from job_store import JobStore
from mailbox_store import MailboxStore
from mail_source import parse_invitation
from user_store import UserStore
from test_mail_jobs import invitation
import admin_server
from integration import join_allowed


class ReviewQueueTests(unittest.TestCase):
    def test_managed_invitation_without_link_is_visible_and_later_link_activates(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=JobStore(Path(tmp)/'jobs.sqlite3')
            no_link=parse_invitation(invitation(url=False),'Ordinary invite','',1900000000,'mailbox','project')[0]
            store.apply_mail('first',[no_link],'processed')
            self.assertEqual(store.get(no_link['id'])['state'],'missing_link')
            self.assertFalse(join_allowed(store.get(no_link['id']),None))
            store.set_decision(no_link['id'],'rejected')
            self.assertEqual(store.get(no_link['id'])['state'],'rejected')
            with_link=parse_invitation(invitation(sequence=1),'Ordinary invite','',1900000001,'mailbox','project')[0]
            store.apply_mail('updated',[with_link],'processed')
            self.assertEqual(store.get(no_link['id'])['state'],'rejected')
            self.assertFalse(store.claim(no_link['id']))
            store.set_decision(no_link['id'],'accepted')
            self.assertEqual(store.get(no_link['id'])['state'],'scheduled')
            self.assertTrue(store.claim(no_link['id']))

    def test_decline_persists_after_reschedule(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=JobStore(Path(tmp)/'jobs.sqlite3')
            first=parse_invitation(invitation(),'Invite','',1900000000,'mailbox','project')[0]
            moved=parse_invitation(invitation(sequence=1,start=2000000600),'Invite','',1900000001,'mailbox','project')[0]
            store.apply_mail('first',[first],'processed')
            store.set_decision(first['id'],'rejected')
            store.apply_mail('moved',[moved],'processed')
            self.assertEqual(store.get(first['id'])['state'],'cancelled')
            self.assertEqual(store.get(moved['id'])['state'],'rejected')
            self.assertFalse(store.claim(moved['id']))

    def test_new_link_cancels_browser_already_joining_old_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=JobStore(Path(tmp)/'jobs.sqlite3')
            first=parse_invitation(invitation(),'Invite','',1900000000,'mailbox','project')[0]
            store.apply_mail('first',[first],'processed')
            self.assertTrue(store.claim(first['id']))
            changed=invitation(sequence=1).replace(b'synthetic-test-room',b'new-room')
            updated=parse_invitation(changed,'Invite','',1900000001,'mailbox','project')[0]
            store.apply_mail('changed',[updated],'processed')
            self.assertEqual(store.get(first['id'])['state'],'cancelled')
            new=[j for j in store.list() if j['state']=='scheduled']
            self.assertEqual(len(new),1)
            self.assertIn('new-room',new[0]['event']['url'])

    def test_user_can_review_only_own_mailbox_and_admin_creates_users(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            env={'ADMIN_USERNAME':'operator','ADMIN_PASSWORD':'operator-secret',
                 'USER_STORE_PATH':str(root/'users.db')}
            with patch.dict(os.environ,env), \
                 patch.object(admin_server,'MailboxStore',lambda:MailboxStore(root/'mailboxes.db',root/'mailboxes.key')), \
                 patch.object(admin_server,'JobStore',lambda:JobStore(root/'jobs.db')):
                users=UserStore()
                alice=users.create('alice','Алиса','secure-password-a','user')
                bob=users.create('bob','Борис','secure-password-b','user')
                self.assertNotIn(b'secure-password-a',(root/'users.db').read_bytes())
                boxes=admin_server.MailboxStore()
                a=boxes.add('alice@example.com','CORP\\alice','mail-secret-a','https://example.com/EWS','project-a',alice['id'])
                b=boxes.add('bob@example.com','CORP\\bob','mail-secret-b','https://example.com/EWS','project-b',bob['id'])
                jobs=admin_server.JobStore()
                event=parse_invitation(invitation(url=False),'Meeting','',1900000000,a['id'],'project-a')[0]
                jobs.apply_mail('one',[event],'processed')
                foreign_event=parse_invitation(invitation(),'Foreign meeting','',1900000000,b['id'],'project-b')[0]
                jobs.apply_mail('foreign',[foreign_event],'processed')
                jobs.update(foreign_event['id'],'indexed')
                with TestClient(admin_server.app,follow_redirects=False) as client:
                    assert client.post('/login',data={'username':'alice','password':'secure-password-a'}).status_code==303
                    dashboard=client.get('/').text
                    self.assertIn('alice@example.com',dashboard)
                    self.assertNotIn('bob@example.com',dashboard)
                    self.assertNotIn('Открыть текст',dashboard)
                    self.assertIn('Ссылка на созвон: не найдена',dashboard)
                    self.assertEqual(client.get('/users').status_code,403)
                    self.assertEqual(client.get('/mailboxes/'+b['id']).status_code,404)
                    self.assertEqual(client.post('/mailboxes',data={}).status_code,403)
                    page=client.get('/mailboxes/'+a['id']).text
                    self.assertIn('Ссылка DION не найдена',page)
                    self.assertNotIn('Обновить ссылку',page)
                    csrf=re.search(r'name="csrf" value="([^"]+)"',page).group(1)
                    self.assertEqual(client.post(f'/mailboxes/{a["id"]}/rotate',data={'csrf':csrf}).status_code,404)
                    foreign=f'/mailboxes/{b["id"]}/meetings/{event["id"]}/decision'
                    self.assertEqual(client.post(foreign,data={'csrf':csrf,'decision':'rejected'}).status_code,404)
                    own=f'/mailboxes/{a["id"]}/meetings/{event["id"]}/decision'
                    self.assertEqual(client.post(own,data={'csrf':csrf,'decision':'rejected'}).status_code,303)
                    self.assertEqual(jobs.get(event['id'])['state'],'rejected')
                    self.assertEqual(client.post(f'/mailboxes/{a["id"]}/toggle',data={'csrf':csrf}).status_code,303)
                    self.assertFalse(boxes.get(a['id'])['enabled'])
                    self.assertTrue(boxes.get(b['id'])['enabled'])
                    jobs.set_decision(event['id'],'accepted')
                    updated=parse_invitation(invitation(sequence=1),'Meeting','',1900000001,a['id'],'project-a')[0]
                    jobs.apply_mail('updated',[updated],'processed')
                    self.assertFalse(join_allowed(jobs.get(event['id']),boxes))
                with TestClient(admin_server.app,follow_redirects=False) as client:
                    client.post('/login',data={'username':'operator','password':'operator-secret'})
                    page=client.get('/users').text
                    csrf=re.search(r'name="csrf" value="([^"]+)"',page).group(1)
                    created=client.post('/users',data={'csrf':csrf,'login':'charlie','display_name':'Чарли',
                        'password':'secure-password-c','role':'admin'})
                    self.assertEqual(created.status_code,303)
                    self.assertEqual(users.authenticate('charlie','secure-password-c')['role'],'admin')


if __name__=='__main__':unittest.main()
