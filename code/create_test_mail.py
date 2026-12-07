"""Send only a self-addressed ICS email: no calendar or scheduler writes."""
import argparse
import json
import uuid
from datetime import datetime, timedelta, timezone
from icalendar import Calendar, Event
from exchangelib import Message, FileAttachment
from calendar_source import connect
from integration_config import DATA, required


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--minutes-ahead', type=int, default=7)
    parser.add_argument('--minutes-long', type=int, default=3)
    parser.add_argument('--url', required=True)
    args = parser.parse_args()
    if args.minutes_ahead < 6 or args.minutes_long < 1:
        parser.error('Allow at least 6 minutes before start and a positive duration')
    start = datetime.now(timezone.utc) + timedelta(minutes=args.minutes_ahead)
    end = start + timedelta(minutes=args.minutes_long)
    uid = str(uuid.uuid4())
    subject = '[DION TEST] Inbox trigger ' + start.strftime('%H:%M UTC')
    calendar = Calendar()
    for key, value in [('version', '2.0'), ('prodid', '-//DION self mail test//RU'), ('method', 'PUBLISH')]:
        calendar.add(key, value)
    event = Event()
    for key, value in [('uid', uid), ('dtstamp', datetime.now(timezone.utc)), ('dtstart', start),
                       ('dtend', end), ('summary', subject), ('url', args.url), ('sequence', 0)]:
        event.add(key, value)
    calendar.add_component(event)
    message = Message(account=connect(), subject=subject, body=f'Самотест входящего письма. {args.url}',
                      to_recipients=[required('EXCHANGE_EMAIL')],
                      attachments=[FileAttachment(name='meeting.ics', content=calendar.to_ical(), content_type='text/calendar')])
    message.send_and_save()
    metadata = {'uid': uid, 'start': start.isoformat(), 'end': end.isoformat(), 'self_mail_sent': True,
                'calendar_written': False, 'job_written': False}
    (DATA/'test-mail.json').write_text(json.dumps(metadata, ensure_ascii=False, indent=2))
    print(json.dumps(metadata, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
