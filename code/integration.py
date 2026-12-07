"""Operator commands and durable Exchange invitation scheduler."""
import argparse
import json
import os
import subprocess
import sys
import sqlite3
import time
from integration_config import DATA, PROJECT
from calendar_source import connect,fetch_events,fetch_managed_events,eligible
from mail_source import sync_inbox
from mailbox_store import MailboxStore
from job_store import JobStore,TERMINAL
from local_archive import JOB_ID, LocalArchive
from service_profile import commission, profile

def sync(account, store):
    trigger=os.getenv('MEETING_TRIGGER','mail')
    if trigger=='mail':return sync_inbox(account,store)
    if trigger!='calendar':raise ValueError('MEETING_TRIGGER must be mail or calendar')
    events=fetch_events(account)
    selected=[e for e in events if eligible(e)]
    for e in selected:store.upsert(e)
    # A full successful calendar snapshot can identify deleted/cancelled events.
    ids={e['id'] for e in selected}
    for job in store.list():
        if job['event'].get('source','calendar')=='calendar' and job['state'] in {'scheduled','joining','recording'} and job['id'] not in ids:
            store.update(job['id'],'cancelled',stop_reason='removed_from_calendar')
    return len(selected)


def join_allowed(job, mailboxes):
    if job['state']!='scheduled' or job.get('decision')=='rejected' or not job['event'].get('url'):
        return False
    mailbox_id=job['event'].get('mailbox_id')
    if not mailbox_id:return True
    try:return bool(mailboxes.get(mailbox_id)['enabled'])
    except KeyError:return False

def run_scheduler(once=False):
    if commission():
        raise ValueError('The commission profile does not run the Exchange scheduler')
    isolated = profile() == 'production'
    legacy_enabled=not isolated and os.getenv('LEGACY_ACCOUNT_ENABLED','true').lower()=='true'
    legacy=connect() if legacy_enabled and all(os.getenv(k) for k in ('EXCHANGE_URL','EXCHANGE_USERNAME','EXCHANGE_PASSWORD','EXCHANGE_EMAIL')) else None
    store=JobStore(); mailboxes=MailboxStore(); children={}; accounts={}
    recovered={}
    for job in store.list():
        if job['state'] in {'joining','recording','transcribing','uploading','indexing'}:
            if isolated:
                store.update(job['id'], 'interrupted', pid=None, error='previous_instance_stopped; local files preserved')
                continue
            try:
                os.kill(job['pid'],0)
                recovered[job['id']]=job['pid']
            except (TypeError,ProcessLookupError):
                store.update(job['id'],'interrupted',error='worker_missing_after_restart; local files preserved')
    print('Exchange scheduler ready',flush=True)
    early=int(os.getenv('JOIN_EARLY_SECONDS','300'))
    prepare=int(os.getenv('BROWSER_PREPARE_SECONDS','60'))
    trigger=os.getenv('MEETING_TRIGGER','mail')
    if trigger not in {'mail','calendar'}:raise ValueError('MEETING_TRIGGER must be mail or calendar')
    poll=int(os.getenv('MAIL_POLL_SECONDS' if trigger=='mail' else 'CALENDAR_POLL_SECONDS',
                       '60' if trigger=='mail' else '20'))
    capacity=int(os.getenv('MAX_CONCURRENT_MEETINGS','2'))
    while True:
        if legacy:
            try:
                count=sync(legacy,store)
                print(f'Exchange legacy synchronized: {count}',flush=True)
            except Exception as exc:
                print(f'Exchange legacy synchronization failed: {type(exc).__name__}',flush=True)
                if once:raise
        for mailbox in mailboxes.list():
            try:
                credentials=mailboxes.get(mailbox['id'],include_password=True)
                signature=(credentials['username'],credentials['password'],credentials['ews_url'])
                if mailbox['id'] not in accounts or accounts[mailbox['id']][0]!=signature:
                    accounts[mailbox['id']]=(signature,connect(credentials))
                lookback=int(os.getenv('MAIL_INITIAL_LOOKBACK_DAYS','365')) if not mailbox['last_sync'] else None
                count=sync_inbox(accounts[mailbox['id']][1],store,mailbox_id=mailbox['id'],
                                 project_id=mailbox['project_id'],lookback_days=lookback)
                calendar_events=fetch_managed_events(accounts[mailbox['id']][1],mailbox['id'],mailbox['project_id'])
                store.apply_calendar_snapshot(mailbox['id'],calendar_events)
                mailboxes.update_sync(mailbox['id'])
                print(f"Mailbox {mailbox['id']} synchronized: {count}; calendar {len(calendar_events)}",flush=True)
            except Exception as exc:
                mailboxes.update_sync(mailbox['id'],type(exc).__name__)
                accounts.pop(mailbox['id'],None)
                print(f"Mailbox {mailbox['id']} synchronization failed: {type(exc).__name__}",flush=True)
                if once:raise
        for key,child in list(children.items()):
            if child.poll() is not None:
                child.log_file.close();children.pop(key)
                if store.get(key)['state'] not in TERMINAL:
                    store.update(key,'error',error=f'worker_exit_{child.returncode}')
        for key,pid in list(recovered.items()):
            try:os.kill(pid,0)
            except ProcessLookupError:
                recovered.pop(key)
                if store.get(key)['state'] not in TERMINAL:store.update(key,'interrupted')
        now=time.time()
        for job in store.list():
            if job['state']!='scheduled':continue
            event=job['event']
            if event['end']<=now:
                store.update(job['id'],'missed');continue
            if not join_allowed(job,mailboxes):continue
            if event['start']-early-prepare<=now and len(children)+len(recovered)<capacity and store.claim(job['id']):
                output=DATA/job['id']; output.mkdir(exist_ok=True)
                log=(output/'worker.log').open('a')
                child=subprocess.Popen([sys.executable,str(PROJECT/'code/meeting_job.py'),job['id']],stdout=log,stderr=log)
                child.log_file=log;children[job['id']]=child
                store.update(job['id'],pid=child.pid)
                print(f"Meeting worker launched: {job['id']}",flush=True)
        if once:return
        time.sleep(poll)

def reindex(store, archive, job_id=None):
    if job_id:
        if not JOB_ID.fullmatch(job_id):
            raise ValueError('Некорректный идентификатор встречи')
        job = store.get(job_id)
        if job['state'] not in {'indexed', 'error', 'interrupted'}:
            raise ValueError('Повторная индексация доступна для готовых, ошибочных и прерванных заданий')
        jobs = [job]
    else:
        jobs = [job for job in store.list() if job['state'] == 'indexed']
    counts = {'indexed': 0, 'already_present': 0, 'missing': 0, 'errors': 0}
    for job in jobs:
        key = job['id']
        try:
            inserted = archive.index_saved(job['event'])
        except FileNotFoundError:
            counts['missing'] += 1
            print(f'Нет локальных файлов протокола: {key}', file=sys.stderr)
        except (ValueError, OSError, TypeError, KeyError, AttributeError, sqlite3.Error) as exc:
            counts['errors'] += 1
            print(f'Ошибка индексации {key}: {type(exc).__name__}', file=sys.stderr)
        else:
            counts['indexed' if inserted else 'already_present'] += 1
            if job_id and job['state'] != 'indexed':
                store.update(key, 'indexed', document_id=key, error=None)
    return counts


def main():
    p=argparse.ArgumentParser(description='Outlook → ВКС → локальное распознавание → встроенный архив')
    p.add_argument('command',choices=['calendar','sync','run','status','reindex'])
    p.add_argument('--once',action='store_true');p.add_argument('--job')
    args=p.parse_args()
    if commission() and args.command in {'calendar', 'sync', 'run'}:
        p.error('The commission profile does not access Exchange')
    if args.command=='reindex':
        try:
            report = reindex(JobStore(), LocalArchive(), args.job)
        except (ValueError, KeyError) as exc:
            p.error(str(exc))
        print(json.dumps(report, ensure_ascii=False))
        return int(bool(report['missing'] or report['errors']))
    elif args.command=='calendar':
        events=fetch_events(connect())
        print(json.dumps({'dion_events':len(events),'selected':[e for e in events if eligible(e)]},ensure_ascii=False,indent=2))
    elif args.command=='sync':print('Exchange synchronized:',sync(connect(),JobStore()))
    elif args.command=='status':print(json.dumps(JobStore().list(),ensure_ascii=False,indent=2))
    elif args.command=='run':run_scheduler(args.once)

if __name__=='__main__':
    sys.exit(main())
