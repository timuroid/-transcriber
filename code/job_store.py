"""Durable meeting states and atomic job claims."""
import json
import hashlib
import os
import sqlite3
import time
import secrets
from pathlib import Path
from cryptography.fernet import Fernet
from integration_config import DATA

TERMINAL = {'indexed','cancelled','missed','empty','error','interrupted','rejected','missing_link'}
class JobStore:
    def __init__(self, path=None, key_path=None):
        self.path = Path(path or os.getenv('JOB_STORE_PATH') or DATA / 'jobs.sqlite3')
        self.key_path = Path(key_path or os.getenv('JOB_SECRET_KEY_PATH') or self.path.with_suffix('.key'))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.key_path.exists():
            try:
                fd = os.open(self.key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
            else:
                with os.fdopen(fd, 'wb') as file:
                    file.write(Fernet.generate_key())
        self.key_path.chmod(0o600)
        self.cipher = Fernet(self.key_path.read_bytes())
        with self.db() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('''CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, event TEXT NOT NULL, state TEXT NOT NULL,
                updated REAL NOT NULL, pid INTEGER, document_id TEXT,
                error TEXT, stop_reason TEXT, actual_join REAL,
                meeting_password BLOB)''')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(jobs)')}
            if 'meeting_password' not in columns:
                db.execute('ALTER TABLE jobs ADD COLUMN meeting_password BLOB')
            db.execute('CREATE TABLE IF NOT EXISTS mail_messages (message_key TEXT PRIMARY KEY, result TEXT NOT NULL, processed REAL NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS mail_versions (identity TEXT PRIMARY KEY, revision TEXT NOT NULL)')
            db.execute("CREATE TABLE IF NOT EXISTS mail_decisions (identity TEXT PRIMARY KEY, decision TEXT NOT NULL CHECK(decision IN ('accepted','rejected')), updated REAL NOT NULL)")
        self.path.chmod(0o600)

    def db(self):
        db=sqlite3.connect(self.path,timeout=30)
        db.row_factory=sqlite3.Row
        return db

    def upsert(self, event):
        state='cancelled' if event['cancelled'] else 'scheduled'
        with self.db() as db:
            db.execute('INSERT INTO jobs(id,event,state,updated) VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET event=excluded.event',
                       (event['id'],json.dumps(event,ensure_ascii=False),state,time.time()))
            if event['cancelled']:
                db.execute("UPDATE jobs SET state='cancelled',updated=? WHERE id=? AND state NOT IN ('indexed','empty')",(time.time(),event['id']))
            # Moving an occurrence supersedes its previous start time.
            for row in db.execute('SELECT id,event,state FROM jobs WHERE id<>?',(event['id'],)).fetchall():
                old=json.loads(row['event'])
                if old['uid']==event['uid'] and old.get('item_id')==event.get('item_id') and row['state']=='scheduled':
                    db.execute("UPDATE jobs SET state='cancelled',stop_reason='rescheduled',updated=? WHERE id=?",(time.time(),row['id']))

    def create_manual(self, mailbox, subject, url, start, end, *, meeting_password=None):
        """Schedule one explicit invitation without making it an Exchange receipt."""
        return self._create_manual('mailbox_id',mailbox['id'],mailbox['project_id'],subject,url,start,end,meeting_password=meeting_password)

    def create_manual_for_user(self, archive, subject, url, start, end, *, meeting_password=None):
        """Schedule a meeting in the user's own archive, with no mailbox."""
        return self._create_manual('archive_id',archive['owner_id'],archive['project_id'],subject,url,start,end,meeting_password=meeting_password)

    def _create_manual(self, destination_key, destination_id, project_id, subject, url, start, end,
                       *, meeting_password=None):
        if meeting_password and (len(meeting_password)>256 or any(c in meeting_password for c in '\r\n')):
            raise ValueError('Код доступа слишком длинный или содержит перенос строки')
        key=secrets.token_hex(12)
        event={'id':key,'uid':f'manual:{key}','mail_identity':f'manual:{key}',
               'source':'manual','subject':subject,'url':url,'start':start,'end':end,
               'cancelled':False,destination_key:destination_id,'project_id':project_id}
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            for row in db.execute("SELECT event,state FROM jobs WHERE state IN ('scheduled','joining','recording','rejected')"):
                prior=json.loads(row['event'])
                if (prior.get('source')=='manual' and prior.get(destination_key)==destination_id
                    and prior.get('url')==url and prior.get('start')==start):
                    raise ValueError('Эта встреча уже добавлена')
            db.execute('INSERT INTO jobs(id,event,state,updated,meeting_password) VALUES(?,?,?,?,?)',
                       (key,json.dumps(event,ensure_ascii=False),'scheduled',time.time(),
                        self.cipher.encrypt(meeting_password.encode()) if meeting_password else None))
        return key

    def list(self):
        with self.db() as db:
            decisions={row['identity']:row['decision'] for row in db.execute('SELECT identity,decision FROM mail_decisions')}
            return [{k:v for k,v in dict(row).items() if k!='meeting_password'}|{'event':json.loads(row['event']),
                               'decision':decisions.get(json.loads(row['event']).get('mail_identity'),'accepted')}
                    for row in db.execute('SELECT * FROM jobs ORDER BY updated DESC')]

    def mail_seen(self, message_key):
        with self.db() as db:
            return db.execute('SELECT 1 FROM mail_messages WHERE message_key=?', (message_key,)).fetchone() is not None

    def apply_mail(self, message_key, events, result):
        """Save receipt and jobs in one transaction; stale updates cannot resurrect jobs."""
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM mail_messages WHERE message_key=?', (message_key,)).fetchone():
                return
            for event in events:
                identity, revision = event['mail_identity'], event['revision']
                previous = db.execute('SELECT revision FROM mail_versions WHERE identity=?', (identity,)).fetchone()
                if previous and tuple(revision) <= tuple(json.loads(previous['revision'])):
                    continue
                db.execute('INSERT INTO mail_versions VALUES(?,?) ON CONFLICT(identity) DO UPDATE SET revision=excluded.revision',
                           (identity, json.dumps(revision)))
                rows = db.execute('SELECT id,event,state FROM jobs ORDER BY updated DESC').fetchall()
                event = dict(event)
                decision_row=db.execute('SELECT decision FROM mail_decisions WHERE identity=?',(identity,)).fetchone()
                decision=decision_row['decision'] if decision_row else 'accepted'
                if not event['cancelled']:
                    same_start = [row for row in rows if (old := json.loads(row['event'])).get('mail_identity') == identity and old['start'] == event['start']]
                    if same_start:
                        current = same_start[0]
                        # A genuinely newer invitation can restore a cancelled slot,
                        # but must not overwrite the old worker's cancellation flag.
                        old_event=json.loads(current['event'])
                        active_link_changed=(current['state'] in {'joining','recording'}
                                             and old_event.get('url')!=event.get('url'))
                        event['id'] = (hashlib.sha256(f"{event['id']}:{revision}".encode()).hexdigest()[:24]
                                       if current['state'] == 'cancelled' or active_link_changed else current['id'])
                for row in rows:
                    old = json.loads(row['event'])
                    if old.get('mail_identity') != identity:
                        continue
                    if row['state'] in {'scheduled', 'joining', 'recording', 'rejected', 'missing_link'} and (event['cancelled'] or row['id'] != event['id']):
                        db.execute("UPDATE jobs SET state='cancelled',stop_reason=?,updated=? WHERE id=?",
                                   ('mail_cancelled' if event['cancelled'] else 'rescheduled', time.time(), row['id']))
                if not event['cancelled']:
                    state='rejected' if decision=='rejected' else 'scheduled' if event.get('url') else 'missing_link'
                    db.execute('INSERT INTO jobs(id,event,state,updated) VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET event=excluded.event',
                               (event['id'], json.dumps(event, ensure_ascii=False), state, time.time()))
                    db.execute("UPDATE jobs SET state=?,updated=? WHERE id=? AND state IN ('scheduled','rejected','missing_link')",
                               (state,time.time(),event['id']))
            db.execute('INSERT INTO mail_messages VALUES(?,?,?)', (message_key, result, time.time()))

    def apply_calendar_snapshot(self, mailbox_id, events, now=None):
        """Add self-organized meetings and recover missing links for Inbox jobs."""
        now = now or time.time()
        calendar_by_slot = {
            (event['mail_identity'], event['start'], event['end']): event
            for event in events
            if event['mailbox_id'] == mailbox_id
        }
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            rows = db.execute('SELECT id,event,state FROM jobs').fetchall()
            by_identity = {}
            for row in rows:
                old = json.loads(row['event'])
                if old.get('mailbox_id') != mailbox_id or not old.get('mail_identity'):
                    continue
                by_identity.setdefault(old['mail_identity'], []).append((row, old))
                if (old.get('source') == 'mail'
                        and row['state'] in {'scheduled', 'missing_link', 'rejected'}
                        and (old.get('end') or 0) > now
                        and (not old.get('url') or old.get('url_from_calendar'))):
                    calendar_item = calendar_by_slot.get((old['mail_identity'], old['start'], old['end']))
                    link = calendar_item.get('url') if calendar_item and not calendar_item['cancelled'] else None
                    if link != old.get('url'):
                        old['url'] = link
                        if link:
                            old['url_from_calendar'] = True
                        else:
                            old.pop('url_from_calendar', None)
                        state = row['state']
                        if state != 'rejected':
                            state = 'scheduled' if link else 'missing_link'
                        db.execute('UPDATE jobs SET event=?,state=?,updated=? WHERE id=?',
                                   (json.dumps(old, ensure_ascii=False), state, now, row['id']))
            observed = set()
            for event in calendar_by_slot.values():
                if not event.get('self_organized', True):
                    continue
                identity = event['mail_identity']
                observed.add(identity)
                related = by_identity.get(identity, [])
                # Mail cancellation is authoritative as well: do not recreate
                # an event from a calendar item after its invitation was cancelled.
                if (any(old.get('source') == 'mail' for _, old in related)
                    or db.execute('SELECT 1 FROM mail_versions WHERE identity=?',(identity,)).fetchone()):
                    continue
                for row, old in related:
                    if (event['cancelled'] or row['id'] != event['id']) and row['state'] in {'scheduled','joining','recording','rejected','missing_link'}:
                        db.execute("UPDATE jobs SET state='cancelled',stop_reason=?,updated=? WHERE id=?",
                                   ('calendar_cancelled' if event['cancelled'] else 'rescheduled',now,row['id']))
                if event['cancelled']:
                    continue
                decision = db.execute('SELECT decision FROM mail_decisions WHERE identity=?',(identity,)).fetchone()
                state = ('rejected' if decision and decision['decision'] == 'rejected'
                         else 'scheduled' if event.get('url') else 'missing_link')
                db.execute('INSERT INTO jobs(id,event,state,updated) VALUES(?,?,?,?) '
                           'ON CONFLICT(id) DO UPDATE SET event=excluded.event',
                           (event['id'],json.dumps(event,ensure_ascii=False),state,now))
                db.execute("UPDATE jobs SET state=?,updated=? WHERE id=? AND state IN ('scheduled','rejected','missing_link')",
                           (state,now,event['id']))
            for row in rows:
                old = json.loads(row['event'])
                if (old.get('mailbox_id') == mailbox_id and old.get('source') == 'calendar'
                    and old.get('mail_identity') not in observed
                    and old.get('end', 0) >= now and row['state'] in {'scheduled','joining','recording','rejected','missing_link'}):
                    db.execute("UPDATE jobs SET state='cancelled',stop_reason='removed_from_calendar',updated=? WHERE id=?",
                               (now,row['id']))

    def get(self, key, include_password=False):
        with self.db() as db:
            row=db.execute('SELECT * FROM jobs WHERE id=?',(key,)).fetchone()
            if row:
                event=json.loads(row['event'])
                decision=db.execute('SELECT decision FROM mail_decisions WHERE identity=?',
                                    (event.get('mail_identity'),)).fetchone()
        if not row: raise KeyError(key)
        item={k:v for k,v in dict(row).items() if k!='meeting_password'}
        if include_password and row['meeting_password']:
            item['meeting_password']=self.cipher.decrypt(row['meeting_password']).decode()
        return item|{'event':event,'decision':decision['decision'] if decision else 'accepted'}

    def set_decision(self, key, decision):
        if decision not in {'accepted','rejected'}:raise ValueError('Invalid meeting decision')
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT event,state FROM jobs WHERE id=?',(key,)).fetchone()
            if row is None:raise KeyError(key)
            event=json.loads(row['event']);identity=event.get('mail_identity')
            if (not identity or row['state'] not in {'scheduled','rejected','missing_link','joining','recording'}
                or (row['state'] in {'scheduled','rejected','missing_link'} and (event.get('end') or 0)<=time.time())):
                raise ValueError('Meeting can no longer be changed')
            db.execute('INSERT INTO mail_decisions VALUES(?,?,?) ON CONFLICT(identity) DO UPDATE SET decision=excluded.decision,updated=excluded.updated',
                       (identity,decision,time.time()))
            for candidate in db.execute('SELECT id,event,state FROM jobs').fetchall():
                other=json.loads(candidate['event'])
                if other.get('mail_identity')!=identity:continue
                if decision=='rejected' and candidate['state'] in {'scheduled','missing_link','joining','recording'}:
                    state='cancelled' if candidate['state'] in {'joining','recording'} else 'rejected'
                    db.execute('UPDATE jobs SET state=?,stop_reason=?,updated=? WHERE id=?',
                               (state,'user_rejected',time.time(),candidate['id']))
                elif decision=='accepted' and candidate['state']=='rejected':
                    state='scheduled' if other.get('url') else 'missing_link'
                    db.execute('UPDATE jobs SET state=?,stop_reason=NULL,updated=? WHERE id=?',
                               (state,time.time(),candidate['id']))

    def update(self, key, state=None, **fields):
        allowed={'pid','document_id','error','stop_reason','actual_join'}
        if fields.keys()-allowed:raise ValueError('Invalid job fields')
        fields['updated']=time.time()
        if state:fields['state']=state
        with self.db() as db:
            db.execute('UPDATE jobs SET '+','.join(f'{k}=?' for k in fields)+' WHERE id=?',(*fields.values(),key))

    def claim(self, key):
        with self.db() as db:
            return db.execute("UPDATE jobs SET state='joining',updated=? WHERE id=? AND state='scheduled'",(time.time(),key)).rowcount==1
