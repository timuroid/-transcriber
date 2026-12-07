import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.testclient import TestClient

import admin_server
from commission_demo import seed_demo
from local_archive import LocalArchive
import service_profile


class CommissionReleaseTests(unittest.TestCase):
    def test_read_only_demo_search_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {
                'MEETING_PROFILE': 'commission',
                'ADMIN_PASSWORD': 'fixture-commission-long-password',
                'ADMIN_PASSWORD_FILE': '',
                'ARCHIVE_STORE_PATH': str(root / 'archive.db'),
                'JOB_STORE_PATH': str(root / 'jobs.db'),
                'MANUAL_ARCHIVE_STORE_PATH': str(root / 'manual.db'),
                'USER_STORE_PATH': str(root / 'users.db'),
            }
            with patch.dict(os.environ, env), TestClient(admin_server.app, follow_redirects=False) as client:
                seed_demo()
                seed_demo()
                with LocalArchive().db() as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM protocols').fetchone()[0], 3)
                self.assertEqual(client.get('/search').status_code, 303)
                self.assertEqual(client.post('/login', data={
                    'username': 'комиссия', 'password': 'не тот пароль',
                }).status_code, 200)
                self.assertEqual(client.post('/login', data={
                    'username': 'commission', 'password': env['ADMIN_PASSWORD'],
                }).status_code, 303)
                self.assertNotIn('Пригласить бота', client.get('/').text)
                self.assertEqual(client.get('/mailboxes').status_code, 403)
                self.assertEqual(client.get('/users').status_code, 403)
                csrf = re.search(r'name="csrf" value="([^"]+)"', client.get('/search').text)[1]
                self.assertEqual(client.post('/meetings/manual', data={'csrf': csrf}).status_code, 403)
                self.assertEqual(client.post('/mailboxes', data={'csrf': csrf}).status_code, 403)
                result = client.post('/search', data={'csrf': csrf, 'q': 'замена футеровки'})
                url = re.search(r'href="(/meetings/[^"]+fragment=1#source-fragment)"', result.text)[1]
                self.assertIn('Замену футеровки запланировали на июль.', client.get(url).text)
                self.assertEqual(client.post('/logout', data={'csrf': csrf}).status_code, 303)
                self.assertEqual(client.get(url).status_code, 303)

    def test_profile_refuses_to_use_an_existing_production_volume_for_demo(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'MEETING_PROFILE': 'commission'}):
            root = Path(tmp)
            with patch.object(service_profile, 'DATA', root):
                (root / 'jobs.sqlite3').touch()
                with self.assertRaises(ValueError):
                    service_profile.prepare_data()
                (root / 'jobs.sqlite3').unlink()
                service_profile.prepare_data()
                service_profile.prepare_data()
                with patch.dict(os.environ, {'MEETING_PROFILE': 'production'}), self.assertRaises(ValueError):
                    service_profile.prepare_data()

    def test_production_ews_endpoint_comes_from_configuration(self):
        configured = 'https://mail.example.test/EWS/Exchange.asmx'
        with patch.dict(os.environ, {'EXCHANGE_URL': configured}):
            self.assertEqual(service_profile.ews_endpoint(configured), configured)
            with self.assertRaises(ValueError):
                service_profile.ews_endpoint('https://elsewhere.example.test/EWS/Exchange.asmx')
