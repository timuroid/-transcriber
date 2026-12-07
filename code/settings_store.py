"""Private operator settings applied by future meeting workers."""
import os
import sqlite3
from pathlib import Path
from integration_config import DATA


class SettingsStore:
    def __init__(self, path=None):
        self.path=Path(path or os.getenv('SETTINGS_STORE_PATH') or DATA/'settings.sqlite3')
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        self.path.chmod(0o600)

    def db(self):
        db=sqlite3.connect(self.path,timeout=30)
        db.row_factory=sqlite3.Row
        return db

    def bot_name(self):
        with self.db() as db:
            row=db.execute("SELECT value FROM settings WHERE key='bot_name'").fetchone()
        return row['value'] if row else os.getenv('MEETING_BOT_NAME','Регистратор встреч')

    def set_bot_name(self, name):
        name=name.strip()
        if not 1<=len(name)<=60 or any(ord(char)<32 or ord(char)==127 for char in name):
            raise ValueError('Имя бота должно содержать от 1 до 60 символов без управляющих знаков')
        with self.db() as db:
            db.execute('''INSERT INTO settings(key,value) VALUES('bot_name',?)
                          ON CONFLICT(key) DO UPDATE SET value=excluded.value''',(name,))
        return name
