"""Deterministic EWS Inbox invitations. Reading never accepts or marks mail read."""
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
import hashlib
import os
from exchangelib import EWSDateTime, FileAttachment
from exchangelib.items import MeetingRequest, MeetingCancellation
from icalendar import Calendar
from calendar_source import extract_url, eligible


def timestamp(value):
    value = getattr(value, 'dt', value)
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError('Invitation needs an explicit date, time and timezone')
    return value.timestamp()


def parse_invitation(content, subject, body, received, mailbox_id=None, project_id=None):
    calendar = Calendar.from_ical(content)
    method = str(calendar.get('METHOD', 'PUBLISH')).upper()
    if method not in {'REQUEST', 'PUBLISH', 'CANCEL'}:
        return []
    result = []
    for component in calendar.walk('VEVENT'):
        # Expanding and updating series requires an occurrence-aware recurrence engine.
        if component.get('RRULE') or component.get('RDATE') or component.get('EXDATE'):
            raise ValueError('Recurring series are not supported; send individual occurrences')
        uid = str(component.get('UID', ''))
        if not uid:
            raise ValueError('Invitation UID is required')
        recurrence = component.get('RECURRENCE-ID')
        if recurrence and recurrence.params.get('RANGE'):
            raise ValueError('Recurring range updates are not supported')
        occurrence = str(timestamp(recurrence)) if recurrence else 'single'
        identity = hashlib.sha256(f'{mailbox_id or "legacy"}:{uid}:{occurrence}'.encode()).hexdigest()[:24]
        cancelled = method == 'CANCEL' or str(component.get('STATUS', '')).upper() == 'CANCELLED'
        start = timestamp(component['DTSTART']) if component.get('DTSTART') else None
        end = timestamp(component['DTEND']) if component.get('DTEND') else None
        if not cancelled and (start is None or end is None or end <= start):
            raise ValueError('Invitation needs DTSTART and DTEND with positive duration')
        url = extract_url(' '.join(str(component.get(k, '')) for k in ('URL', 'DESCRIPTION', 'LOCATION')) + ' ' + str(body or ''))
        event = {'uid': uid, 'mail_identity': identity, 'source': 'mail',
                 'subject': str(component.get('SUMMARY', subject) or subject), 'url': url,
                 'start': start, 'end': end, 'cancelled': cancelled,
                 'mailbox_id': mailbox_id, 'project_id': project_id,
                 'revision': [int(component.get('SEQUENCE', 0)),
                              timestamp(component['DTSTAMP']) if component.get('DTSTAMP') else received]}
        # Managed mailboxes must show every structured invitation, including
        # ones that cannot be recorded because no supported DION URL was found.
        if cancelled or mailbox_id or (url and eligible(event)):
            event['id'] = hashlib.sha256(f'mail:{identity}:{start}'.encode()).hexdigest()[:24]
            result.append(event)
    return result


def invitation_contents(item):
    if isinstance(item, (MeetingRequest, MeetingCancellation)):
        # EWS returns meeting mail without a public UID field. Its MIME calendar
        # includes UID, SEQUENCE and METHOD, including cancellation without a URL.
        message = BytesParser(policy=policy.default).parsebytes(bytes(item.mime_content))
        for part in message.walk():
            if part.get_content_type() == 'text/calendar':
                yield part.get_payload(decode=True)
    else:
        for attachment in item.attachments or []:
            if isinstance(attachment, FileAttachment) and (
                (attachment.name or '').lower().endswith('.ics') or
                (attachment.content_type or '').lower().startswith('text/calendar')):
                yield attachment.content


def sync_inbox(account, store, now=None, mailbox_id=None, project_id=None, lookback_days=None):
    now = now or datetime.now(timezone.utc)
    days=int(lookback_days or os.getenv('MAIL_LOOKBACK_DAYS', '14'))
    since = EWSDateTime.from_datetime(now - timedelta(days=days))
    query = account.inbox.filter(datetime_received__gte=since)
    prefix = '' if mailbox_id else os.getenv('MEETING_TEST_SUBJECT_PREFIX', '')
    if prefix:
        query = query.filter(subject__startswith=prefix)
    count = skipped = 0
    # QuerySet pages through the whole bounded date range. No first-page limit.
    for item in query.only('subject', 'datetime_received').order_by('datetime_received'):
        message_key = f'{mailbox_id or "legacy"}:{item.id}:{item.changekey}'
        if store.mail_seen(message_key):
            continue
        fields = ['subject', 'datetime_received', 'body', 'attachments']
        if isinstance(item, (MeetingRequest, MeetingCancellation)):
            fields.append('mime_content')
        item = next(account.fetch(ids=[item], only_fields=fields))
        if isinstance(item, Exception):
            raise item
        try:
            events = []
            for content in invitation_contents(item):
                events.extend(parse_invitation(content, item.subject or '', item.body,
                                               item.datetime_received.timestamp(),mailbox_id,project_id))
        except (ValueError, KeyError, TypeError):
            # Keep content out of logs. A changed message can be processed again.
            store.apply_mail(message_key, [], 'invalid_invitation')
            skipped += 1
            continue
        store.apply_mail(message_key, events, 'processed' if events else 'no_supported_invitation')
        count += len(events)
        skipped += not events
    return {'events': count, 'skipped_messages': skipped}
