"""Local administrator-managed users with salted password hashes."""
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from integration_config import DATA
from service_profile import DEMO_OWNER, DEMO_USER, commission

BUILTIN_ADMIN = 'builtin-admin'
LOGIN = re.compile(r'^[A-Za-z0-9._-]{3,64}$')


class UserStore:
    def __init__(self, path=None):
        self.path = path or os.getenv('USER_STORE_PATH') or DATA / 'users.sqlite3'
        with self.db() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('''CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY, login TEXT NOT NULL UNIQUE, display_name TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('admin','user')),
                salt BLOB NOT NULL, password_hash BLOB NOT NULL, created REAL NOT NULL)''')
        os.chmod(self.path, 0o600)

    def db(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def public(row):
        item = dict(row)
        item.pop('salt', None)
        item.pop('password_hash', None)
        return item

    @staticmethod
    def builtin():
        return {'id': BUILTIN_ADMIN,
                'login': os.getenv('ADMIN_USERNAME') or os.getenv('PANEL_USERNAME', 'dion-admin'),
                'display_name': 'Основной администратор', 'role': 'admin'}

    def list(self):
        if commission():
            return [DEMO_USER.copy()]
        with self.db() as db:
            return [self.builtin()] + [self.public(row) for row in db.execute('SELECT * FROM users ORDER BY created')]

    def get(self, user_id):
        if commission():
            if user_id == DEMO_OWNER:
                return DEMO_USER.copy()
            raise KeyError(user_id)
        if user_id == BUILTIN_ADMIN:
            return self.builtin()
        with self.db() as db:
            row = db.execute('SELECT * FROM users WHERE id=?', (user_id,)).fetchone()
        if row is None:
            raise KeyError(user_id)
        return self.public(row)

    def create(self, login, display_name, password, role):
        login = login.strip().lower()
        display_name = display_name.strip()
        if not LOGIN.fullmatch(login) or not display_name or len(display_name) > 120:
            raise ValueError('Укажите имя и логин из 3–64 латинских букв, цифр, точек или дефисов')
        if not 12 <= len(password) <= 1024:
            raise ValueError('Пароль пользователя должен содержать от 12 до 1024 символов')
        if role not in {'admin', 'user'}:
            raise ValueError('Неверная роль')
        if login == self.builtin()['login'].lower():
            raise ValueError('Такой логин уже занят')
        salt = secrets.token_bytes(16)
        user_id = secrets.token_hex(12)
        digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
        with self.db() as db:
            db.execute('INSERT INTO users VALUES(?,?,?,?,?,?,?)',
                       (user_id, login, display_name, role, salt, digest, time.time()))
        return self.get(user_id)

    def authenticate(self, login, password):
        with self.db() as db:
            row = db.execute('SELECT * FROM users WHERE login=?', (login.strip().lower(),)).fetchone()
        if not row:
            return None
        candidate = hashlib.scrypt(password.encode(), salt=row['salt'], n=2**14, r=8, p=1)
        return self.public(row) if hmac.compare_digest(candidate, row['password_hash']) else None
