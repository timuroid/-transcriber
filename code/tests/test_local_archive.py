import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.testclient import TestClient

import admin_server
from job_store import JobStore
from local_archive import LocalArchive, NO_MATCH, event_scope
from manual_archive_store import ManualArchiveStore
from user_store import UserStore


class ArchiveTests(unittest.TestCase):
    def test_reindex_replaces_fragments_and_rejects_foreign_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = LocalArchive(Path(tmp) / 'archive.db')
            event = {'id': 'a' * 24, 'archive_id': 'test', 'subject': 'Проект'}
            scope = event_scope(event)
            protocol = '[12.0–14.5] Участник 2: Обновление футеровки перенесли на июль.'
            self.assertTrue(archive.index(event, protocol))
            self.assertFalse(archive.index(event, protocol))
            hit = archive.answer('Когда обновят футеровку?', [scope])['sources'][0]
            self.assertEqual((hit['start'], hit['label']), (12, 'Участник 2'))
            self.assertIsNone(archive.fragment(event['id'], 'legacy', 1))
            self.assertEqual(archive.answer('футеровку', ['legacy'])['answer'], NO_MATCH)
            event['subject'] = 'Обновление футеровки'
            self.assertTrue(archive.index(event, protocol + '\n[20–22] Участник 1: Заказ стройматериалов.'))
            sources = archive.answer('футеровку', [scope])['sources']
            self.assertEqual(len(sources), 1)
            event['subject'] = 'Проект'
            self.assertTrue(archive.index(event, 'Новый график обслуживания'))
            self.assertEqual(archive.answer('футеровку', [scope])['answer'], NO_MATCH)

    def test_authenticated_search_and_click_through_never_show_other_owners(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = {f'{name}_STORE_PATH': str(root / f'{name.lower()}.db')
                     for name in ('JOB', 'ARCHIVE', 'USER', 'MANUAL_ARCHIVE', 'MAILBOX', 'SETTINGS')}
            paths['MAILBOX_KEY_PATH'] = str(root / 'mailboxes.key')
            with patch.dict(os.environ, paths):
                users = UserStore()
                for login in ('alice', 'bob'):
                    users.create(login, login, 'fixture-password', 'user')
                jobs = JobStore()
                archive = LocalArchive()
                keys = {}
                for user in users.list():
                    login = user['login']
                    if login not in ('alice', 'bob'):
                        continue
                    destination = ManualArchiveStore().ensure(user['id'], f'local:{login}')
                    key = jobs.create_manual_for_user(destination, 'Проверка',
                            f'https://dion.vc/event/{login}', time.time() + 120, time.time() + 240)
                    keys[login] = key
                    archive.index(jobs.get(key)['event'], f'[8–10] Участник 1: Календарь {login} <проверка>')
                with TestClient(admin_server.app, follow_redirects=False) as client:
                    self.assertEqual(client.get('/search').status_code, 303)
                    self.assertEqual(client.post('/login', data={
                        'username': 'alice', 'password': 'fixture-password',
                    }).status_code, 303)
                    csrf = re.search(r'name="csrf" value="([^"]+)"', client.get('/search').text)[1]
                    self.assertEqual(client.post('/search', data={'q': 'Календарь'}).status_code, 403)
                    denied = 'personal:' + next(u['id'] for u in users.list() if u['login'] == 'bob')
                    self.assertEqual(client.post('/search', data={'q': 'Календарь', 'scope': denied,
                                                                 'csrf': csrf}).status_code, 404)
                    response = client.post('/search', data={'q': 'Календарь', 'csrf': csrf})
                    self.assertIn('Календарь alice &lt;проверка&gt;', response.text)
                    self.assertNotIn('Календарь bob', response.text)
                    cite = re.search(r'href="(/meetings/[^"]+fragment=1#source-fragment)"', response.text)[1]
                    self.assertIn('Найденный фрагмент', client.get(cite).text)
                    self.assertEqual(client.get(f"/meetings/{keys['bob']}/transcript?fragment=1").status_code, 404)
