"""Private operator mailbox registry. Passwords never leave the encrypted store."""
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path
from cryptography.fernet import Fernet
from integration_config import DATA

EMAIL = re.compile(r'^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$')


class MailboxStore:
    def __init__(self, path=None, key_path=None):
        self.path = Path(path or os.getenv('MAILBOX_STORE_PATH') or DATA / 'mailboxes.sqlite3')
        self.key_path = Path(key_path or os.getenv('MAILBOX_KEY_PATH') or DATA / 'mailboxes.key')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.key_path.exists():
            try:
                fd = os.open(self.key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
            else:
                with os.fdopen(fd, 'wb') as file:
                    file.write(Fernet.generate_key())
        for _ in range(30):
            if self.key_path.exists() and self.key_path.stat().st_size:
                break
            time.sleep(.1)
        self.key_path.chmod(0o600)
        self.cipher = Fernet(self.key_path.read_bytes())
        with self.db() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('''CREATE TABLE IF NOT EXISTS mailboxes (
                id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE, username TEXT NOT NULL,
                ews_url TEXT NOT NULL, password BLOB NOT NULL, project_id TEXT NOT NULL,
                connector_token TEXT NOT NULL UNIQUE, enabled INTEGER NOT NULL DEFAULT 1,
                created REAL NOT NULL, last_sync REAL, last_error TEXT,
                owner_id TEXT NOT NULL DEFAULT 'builtin-admin')''')
            columns={row['name'] for row in db.execute('PRAGMA table_info(mailboxes)')}
            if 'owner_id' not in columns:
                db.execute("ALTER TABLE mailboxes ADD COLUMN owner_id TEXT NOT NULL DEFAULT 'builtin-admin'")
        self.path.chmod(0o600)

    def db(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def public(row):
        item = dict(row)
        item.pop('password', None)
        item.pop('connector_token', None)
        return item

    def list(self):
        with self.db() as db:
            return [self.public(row) for row in db.execute('SELECT * FROM mailboxes ORDER BY created DESC')]

    def has_email(self, email):
        with self.db() as db:
            return db.execute('SELECT 1 FROM mailboxes WHERE email=?', (email,)).fetchone() is not None

    def get(self, mailbox_id, include_password=False):
        with self.db() as db:
            row = db.execute('SELECT * FROM mailboxes WHERE id=?', (mailbox_id,)).fetchone()
        if row is None:
            raise KeyError(mailbox_id)
        item = self.public(row)
        if include_password:
            item['password'] = self.cipher.decrypt(row['password']).decode()
        return item

    def add(self, email, username, password, ews_url, project_id, owner_id='builtin-admin'):
        email = email.strip().lower()
        if not EMAIL.fullmatch(email) or not username.strip() or not password:
            raise ValueError('Укажите адрес почты, доменный логин и пароль')
        if not ews_url.startswith('https://'):
            raise ValueError('Для Exchange нужен HTTPS-адрес EWS')
        mailbox_id = secrets.token_hex(12)
        with self.db() as db:
            db.execute('''INSERT INTO mailboxes
                (id,email,username,ews_url,password,project_id,connector_token,created,owner_id)
                VALUES(?,?,?,?,?,?,?,?,?)''',
                (mailbox_id,email,username.strip(),ews_url.strip(),self.cipher.encrypt(password.encode()),
                 project_id,secrets.token_urlsafe(32),time.time(),owner_id))
        return self.get(mailbox_id)

    def assign(self, mailbox_id, owner_id):
        with self.db() as db:
            if not db.execute('UPDATE mailboxes SET owner_id=? WHERE id=?',(owner_id,mailbox_id)).rowcount:
                raise KeyError(mailbox_id)

    def set_enabled(self, mailbox_id, enabled):
        with self.db() as db:
            if not db.execute('UPDATE mailboxes SET enabled=? WHERE id=?', (int(enabled),mailbox_id)).rowcount:
                raise KeyError(mailbox_id)

    def update_credentials(self, mailbox_id, username, password, ews_url):
        if not username.strip() or not password or not ews_url.startswith('https://'):
            raise ValueError('Укажите доменный логин, пароль и HTTPS-адрес EWS')
        with self.db() as db:
            if not db.execute('''UPDATE mailboxes SET username=?,password=?,ews_url=?,last_error=NULL
                WHERE id=?''',(username.strip(),self.cipher.encrypt(password.encode()),ews_url.strip(),mailbox_id)).rowcount:
                raise KeyError(mailbox_id)

    def update_sync(self, mailbox_id, error=None):
        with self.db() as db:
            db.execute('UPDATE mailboxes SET last_sync=?,last_error=? WHERE id=?',
                       (time.time(),error,mailbox_id))
