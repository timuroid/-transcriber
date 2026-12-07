"""Exchange EWS calendar source; no Graph registration needed for on-prem Exchange."""
from datetime import datetime, timedelta, timezone
import hashlib
import html
import re
from exchangelib import Account, Configuration, Credentials, DELEGATE, NTLM, Version
from exchangelib.version import EXCHANGE_2019
from exchangelib.protocol import BaseProtocol
from integration_config import required, comma_values
from meeting_services import get_adapter, UnsupportedMeetingUrl
from service_profile import ews_endpoint, profile

def connect(mailbox=None):
    BaseProtocol.TIMEOUT = 30
    url = mailbox['ews_url'] if mailbox else required('EXCHANGE_URL')
    if profile() == 'production':
        url = ews_endpoint(url)
    config = Configuration(
        service_endpoint=url,
        credentials=Credentials(mailbox['username'] if mailbox else required('EXCHANGE_USERNAME'),
                                mailbox['password'] if mailbox else required('EXCHANGE_PASSWORD')),
        auth_type=NTLM, version=Version(build=EXCHANGE_2019),
    )
    return Account(primary_smtp_address=mailbox['email'] if mailbox else required('EXCHANGE_EMAIL'), config=config,
                   autodiscover=False, access_type=DELEGATE)

def extract_url(body, location=''):
    for raw in re.findall(r'https://[^\s<>"\']+', html.unescape(str(body or '')+' '+str(location or ''))):
        url = raw.rstrip('.,);]')
        try:
            get_adapter(url)
            return url
        except UnsupportedMeetingUrl:
            continue
    return None

def appointment(item):
    url = extract_url(item.body, item.location)
    if not url:
        return None
    start = item.start.timestamp()
    end = item.end.timestamp()
    # EWS item id can change when an invitation is accepted. UID is stable.
    uid = str(item.uid or item.id)
    key = hashlib.sha256(f'{uid}:{start}'.encode()).hexdigest()[:24]
    return {'id':key,'uid':uid,'item_id':item.id,'subject':str(item.subject or ''),'url':url,
            'start':start,'end':end,'cancelled':bool(item.is_cancelled)}

def fetch_events(account, now=None, days=7):
    now = now or datetime.now(timezone.utc)
    return [e for item in account.calendar.view(start=now-timedelta(hours=6), end=now+timedelta(days=days))
            if (e := appointment(item)) is not None]

def fetch_managed_events(account, mailbox_id, project_id, now=None, days=7):
    """Return standalone appointments for job discovery and Inbox link recovery."""
    now = now or datetime.now(timezone.utc)
    events = []
    for item in account.calendar.view(start=now-timedelta(hours=6), end=now+timedelta(days=days)):
        organizer = getattr(item, 'organizer', None)
        self_organized = (str(getattr(organizer, 'email_address', '')).lower()
                          == account.primary_smtp_address.lower())
        # CalendarView expands series, but the Inbox parser deliberately does
        # not manage recurring series. Do not create a second identity here.
        if str(getattr(item, 'type', 'Single')) != 'Single' or getattr(item, 'is_all_day', False):
            continue
        start, end = item.start.timestamp(), item.end.timestamp()
        if end <= start:
            continue
        uid = str(item.uid or item.id)
        identity = hashlib.sha256(f'{mailbox_id}:{uid}:single'.encode()).hexdigest()[:24]
        events.append({
            'id': hashlib.sha256(f'mail:{identity}:{start}'.encode()).hexdigest()[:24],
            'uid': uid, 'mail_identity': identity, 'source': 'calendar',
            'subject': str(item.subject or ''), 'url': extract_url(item.body, item.location),
            'start': start, 'end': end, 'cancelled': bool(item.is_cancelled),
            'mailbox_id': mailbox_id, 'project_id': project_id,
            'self_organized': self_organized,
        })
    return events

def eligible(event):
    """Use explicit test restrictions until operator enables the full calendar."""
    import os
    prefix = os.getenv('MEETING_TEST_SUBJECT_PREFIX','')
    allowed = comma_values('MEETING_URL_ALLOWLIST')
    return (not prefix or event['subject'].startswith(prefix)) and (not allowed or event['url'] in allowed)
