import os
import re
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from starlette.testclient import TestClient

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import admin_server
from integration import join_allowed
from job_store import JobStore
from mailbox_store import MailboxStore
from manual_archive_store import ManualArchiveStore
from settings_store import SettingsStore
from user_store import UserStore


class ManualArchiveSettingsTests(unittest.TestCase):
    def test_user_without_mailbox_can_invite_and_owns_private_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            env={'ADMIN_USERNAME':'operator','ADMIN_PASSWORD':'operator-secret',
                 'USER_STORE_PATH':str(root/'users.db'),
                 'MANUAL_ARCHIVE_STORE_PATH':str(root/'manual_archives.db'),
                 'SETTINGS_STORE_PATH':str(root/'settings.db'),
                 'ARCHIVE_STORE_PATH':str(root/'archive.db')}
            jobs=JobStore(root/'jobs.db')
            boxes=MailboxStore(root/'mailboxes.db',root/'mailboxes.key')
            with patch.dict(os.environ,env), \
                 patch.object(admin_server,'JobStore',lambda:jobs), \
                 patch.object(admin_server,'MailboxStore',lambda:boxes), \
                 patch.object(admin_server,'DATA',root):
                users=UserStore()
                alice=users.create('alice','Алиса','secure-password-a','user')
                users.create('bob','Борис','secure-password-b','user')
                start=datetime.now(admin_server.MOSCOW)+timedelta(minutes=40)
                end=start+timedelta(hours=1)
                payload={'subject':'Без почты','url':'https://dion.vc/event/no-mailbox',
                         'start':start.strftime('%Y-%m-%dT%H:%M'),
                         'end':end.strftime('%Y-%m-%dT%H:%M')}
                with TestClient(admin_server.app,follow_redirects=False) as client:
                    self.assertEqual(client.post('/login',data={'username':'alice','password':'secure-password-a'}).status_code,303)
                    page=client.get('/').text
                    self.assertIn('Пригласить бота',page)
                    self.assertIn('Личный архив · без почты',page)
                    self.assertNotIn('Проверка почты — раз в минуту',page.split('</main>')[0])
                    csrf=re.search(r'name="csrf" value="([^"]+)"',page).group(1)
                    response=client.post('/meetings/manual',data={'csrf':csrf,**payload})
                    self.assertEqual(response.status_code,303)
                    archive=ManualArchiveStore().get(alice['id'])
                    self.assertEqual(archive['project_id'],'local:personal:'+alice['id'])
                    job=jobs.list()[0]
                    self.assertEqual(job['event']['archive_id'],alice['id'])
                    self.assertNotIn('mailbox_id',job['event'])
                    self.assertTrue(join_allowed(job,boxes))
                    future=jobs.create_manual_for_user(archive,'Позже',payload['url']+'-later',
                                                       time.time()+7200,time.time()+10800)
                    past=jobs.create_manual_for_user(archive,'Раньше',payload['url']+'-past',
                                                     time.time()-7200,time.time()-3600)
                    ordered=client.get('/').text
                    self.assertLess(ordered.index('Позже'),ordered.index('Без почты'))
                    self.assertLess(ordered.index('Без почты'),ordered.index('Раньше'))
                    self.assertIn('Ссылка на созвон: <a href="https://dion.vc/event/no-mailbox"',ordered)
                    self.assertNotIn('href="javascript:',admin_server.meeting_link('javascript:alert(1)'))
                    filtered=client.get('/?hide_past=1').text
                    self.assertIn('Позже',filtered)
                    self.assertNotIn('Раньше',filtered)
                    self.assertIn('checked',filtered)
                    self.assertEqual(client.get('/chatgpt').headers['location'], '/search')
                    self.assertIn('Личный архив · alice', client.get('/search').text)
                    transcript=root/job['id']/f"meeting-{job['id']}.md"
                    transcript.parent.mkdir()
                    transcript.write_text('Участник 1: <пример>',encoding='utf-8')
                    self.assertIn('&lt;пример&gt;',client.get('/meetings/'+job['id']+'/transcript').text)
                    self.assertEqual(client.post('/meetings/'+job['id']+'/decision',
                                                 data={'csrf':csrf,'decision':'rejected'}).status_code,303)
                    self.assertFalse(join_allowed(jobs.get(job['id']),boxes))
                with TestClient(admin_server.app,follow_redirects=False) as client:
                    client.post('/login',data={'username':'bob','password':'secure-password-b'})
                    own=client.get('/').text
                    self.assertNotIn('Без почты',own)
                    self.assertNotIn('Личный архив · alice', client.get('/search').text)
                    self.assertEqual(client.get('/meetings/'+job['id']+'/transcript').status_code,404)
                    csrf=re.search(r'name="csrf" value="([^"]+)"',own).group(1)
                    self.assertEqual(client.post('/meetings/'+future+'/decision',
                                                 data={'csrf':csrf,'decision':'rejected'}).status_code,404)
                    self.assertEqual(client.get('/settings').status_code,403)
                with TestClient(admin_server.app,follow_redirects=False) as client:
                    client.post('/login',data={'username':'operator','password':'operator-secret'})
                    self.assertIn('Без почты',client.get('/').text)
                    settings=client.get('/settings').text
                    csrf=re.search(r'name="csrf" value="([^"]+)"',settings).group(1)
                    saved=client.post('/settings',data={'csrf':csrf,'bot_name':'Архивариус встреч'})
                    self.assertEqual(saved.status_code,303)
                    self.assertEqual(SettingsStore().bot_name(),'Архивариус встреч')
                    self.assertIn('Архивариус встреч',client.get('/settings').text)
                    invalid=client.post('/settings',data={'csrf':csrf,'bot_name':'\n'})
                    self.assertEqual(invalid.status_code,200)
                    self.assertEqual(SettingsStore().bot_name(),'Архивариус встреч')

if __name__=='__main__':unittest.main()
