"""Private ownership for meetings added without email."""
import os
import secrets
import sqlite3
import time
from pathlib import Path
from integration_config import DATA


class ManualArchiveStore:
    def __init__(self, path=None):
        self.path=Path(path or os.getenv('MANUAL_ARCHIVE_STORE_PATH') or DATA/'manual_archives.sqlite3')
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS manual_archives (
                owner_id TEXT PRIMARY KEY, project_id TEXT NOT NULL,
                connector_token TEXT NOT NULL UNIQUE, created REAL NOT NULL)''')
        self.path.chmod(0o600)

    def db(self):
        db=sqlite3.connect(self.path,timeout=30)
        db.row_factory=sqlite3.Row
        return db

    def get(self, owner_id):
        with self.db() as db:
            row=db.execute('SELECT owner_id, project_id, created FROM manual_archives WHERE owner_id=?',(owner_id,)).fetchone()
        if row is None:raise KeyError(owner_id)
        return dict(row)

    def list(self):
        with self.db() as db:
            return [dict(row) for row in db.execute('SELECT owner_id, project_id, created FROM manual_archives ORDER BY created')]

    def ensure(self, owner_id, project_id):
        with self.db() as db:
            db.execute('''INSERT OR IGNORE INTO manual_archives VALUES(?,?,?,?)''',
                       (owner_id,project_id,secrets.token_urlsafe(32),time.time()))
        return self.get(owner_id)
