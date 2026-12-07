import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from exchangelib.errors import UnauthorizedError
from starlette.testclient import TestClient
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from mailbox_store import MailboxStore
from user_store import UserStore
from mail_source import parse_invitation
from test_mail_jobs import invitation
import admin_server


class MailboxAdminTests(unittest.TestCase):
    def test_credentials_encrypted_and_retired_token_not_exposed(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=MailboxStore(Path(tmp)/'accounts.db',Path(tmp)/'accounts.key')
            first=store.add('a@example.com','CORP\\a','distinct-password','https://mail.example.com/EWS/Exchange.asmx','project-a')
            second=store.add('b@example.com','CORP\\b','second-password','https://mail.example.com/EWS/Exchange.asmx','project-b')
            self.assertNotIn('password',str(store.list()))
            self.assertNotIn(b'distinct-password',Path(tmp,'accounts.db').read_bytes())
            self.assertEqual(store.get(first['id'],include_password=True)['password'],'distinct-password')
            self.assertNotIn('connector_token', first)
            self.assertNotIn('connector_token', second)
            store.set_enabled(first['id'],False)
            self.assertFalse(store.get(first['id'])['enabled'])

    def test_same_invitation_on_two_mailboxes_creates_distinct_jobs(self):
        content=invitation()
        first=parse_invitation(content,'[DION TEST] Test','',1900000000,'a','project-a')[0]
        second=parse_invitation(content,'[DION TEST] Test','',1900000000,'b','project-b')[0]
        self.assertNotEqual(first['id'],second['id'])
        self.assertEqual(first['project_id'],'project-a')
        self.assertEqual(second['project_id'],'project-b')

    def test_admin_login_and_csrf_gate_mailbox_changes(self):
        with patch.dict(os.environ,{'ADMIN_USERNAME':'operator','ADMIN_PASSWORD':'test-secret'}):
            with TestClient(admin_server.app,follow_redirects=False) as client:
                self.assertEqual(client.get('/').status_code,303)
                self.assertEqual(client.post('/login',data={'username':'operator','password':'wrong'}).status_code,200)
                login=client.post('/login',data={'username':'operator','password':'test-secret'})
                self.assertEqual(login.status_code,303)
                self.assertIn('httponly',login.headers['set-cookie'].lower())
                self.assertEqual(client.get('/').status_code,200)
                self.assertEqual(client.get('/guide').status_code,303)
                self.assertIn('id="info-dialog"',client.get('/').text)
                self.assertEqual(client.post('/mailboxes',data={'email':'a@example.com'}).status_code,403)

    def test_admin_adds_mailbox_and_sees_its_folder_without_password(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=MailboxStore(Path(tmp)/'accounts.db',Path(tmp)/'accounts.key')
            with patch.dict(os.environ,{'ADMIN_USERNAME':'operator','ADMIN_PASSWORD':'test-secret'}), \
                 patch.object(admin_server,'MailboxStore',lambda:store), \
                 patch.object(admin_server,'validate_connection'):
                with TestClient(admin_server.app,follow_redirects=False) as client:
                    client.post('/login',data={'username':'operator','password':'test-secret'})
                    page=client.get('/').text
                    csrf=re.search(r'name="csrf" value="([^"]+)"',page).group(1)
                    added=client.post('/users/builtin-admin/mailboxes',data={'csrf':csrf,'email':'person@example.com',
                        'username':'CORP\\person','password':'private-mail-password',
                        'ews_url':'https://mail.example.com/EWS/Exchange.asmx'})
                    self.assertEqual(added.status_code,303)
                    detail=client.get(added.headers['location']).text
                    self.assertIn('Подключённые ящики',detail)
                    self.assertIn('person@example.com',detail)
                    self.assertIn('person@example.com',client.get('/search').text)
                    self.assertNotIn('private-mail-password',detail)
                    self.assertTrue(store.list()[0]['project_id'].startswith('local:'))

    def test_user_connects_only_to_the_configured_exchange_under_their_own_account(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            endpoint = 'https://mail.example.com/EWS/Exchange.asmx'
            paths = {
                'USER_STORE_PATH': str(root/'users.db'),
                'JOB_STORE_PATH': str(root/'jobs.db'),
                'MAILBOX_STORE_PATH': str(root/'mailboxes.db'),
                'MAILBOX_KEY_PATH': str(root/'mailboxes.key'),
                'EXCHANGE_URL': endpoint,
            }
            with patch.dict(os.environ, paths):
                users = UserStore()
                alice = users.create('alice', 'Alice', 'alice-login-password', 'user')
                bob = users.create('bob', 'Bob', 'bob-login-password', 'user')
                store = MailboxStore()
                with patch.object(admin_server, 'validate_connection') as verify, \
                     TestClient(admin_server.app, follow_redirects=False) as client:
                    self.assertEqual(client.post('/mailboxes', data={}).status_code, 303)
                    self.assertEqual(client.post('/login', data={
                        'username': 'alice', 'password': 'alice-login-password',
                    }).status_code, 303)
                    page = client.get('/mailboxes').text
                    self.assertIn('Подключить ящик', page)
                    self.assertNotIn('name="ews_url"', page)
                    csrf = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
                    form = {
                        'csrf': csrf, 'email': 'Alice@Example.com', 'username': 'alice-news',
                        'password': 'distinct-exchange-password', 'ews_url': 'https://unconfigured.example.test/ews',
                    }
                    self.assertEqual(client.post('/mailboxes', data={**form, 'csrf': 'invalid'}).status_code, 403)
                    self.assertEqual(client.post('/mailboxes', data={**form, 'owner_id': bob['id']}).status_code, 400)
                    self.assertEqual(client.post(f'/users/{bob["id"]}/mailboxes', data=form).status_code, 403)
                    verify.assert_not_called()

                    verify.side_effect = UnauthorizedError('invalid credentials')
                    error = client.post('/mailboxes', data=form)
                    self.assertIn('data-auto-open', error.text)
                    self.assertIn('Alice@Example.com', error.text)
                    self.assertIn('alice-news', error.text)
                    self.assertNotIn(form['password'], error.text)
                    self.assertEqual(store.list(), [])

                    verify.side_effect = None
                    response = client.post('/mailboxes', data=form)
                    self.assertEqual(response.status_code, 303)
                    verify.assert_called_with({
                        'email': 'alice@example.com', 'username': 'alice-news',
                        'password': form['password'], 'ews_url': endpoint,
                    })
                    first = store.list()[0]
                    self.assertEqual(first['owner_id'], alice['id'])
                    self.assertTrue(first['project_id'].startswith('local:'))
                    self.assertEqual(response.headers['location'], f'/mailboxes/{first["id"]}')
                    self.assertIn('alice@example.com', client.get(response.headers['location']).text)
                    self.assertIn('alice@example.com', client.get('/search').text)
                    self.assertEqual(client.post('/mailboxes', data={**form, 'email': 'alias@example.com'}).status_code, 303)
                    self.assertEqual(len(store.list()), 2)
                    dup = client.post('/mailboxes', data=form)
                    self.assertIn('Этот адрес уже подключён', dup.text)
                    self.assertEqual(len({mailbox['project_id'] for mailbox in store.list()}), 2)

                    client.post('/logout', data={'csrf': csrf})
                    client.post('/login', data={'username': 'bob', 'password': 'bob-login-password'})
                    self.assertNotIn('alice@example.com', client.get('/mailboxes').text)
                    self.assertEqual(client.get(response.headers['location']).status_code, 404)

if __name__=='__main__':unittest.main()
