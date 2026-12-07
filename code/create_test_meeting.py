"""Create a self-only calendar meeting and send its test invitation to the same mailbox."""
import argparse
import json
from datetime import datetime,timedelta,timezone
from zoneinfo import ZoneInfo
from exchangelib import CalendarItem,EWSDateTime,HTMLBody,Attendee,Mailbox,Message,FileAttachment
from integration_config import DATA,required
from calendar_source import connect,appointment
from job_store import JobStore

def main():
    p=argparse.ArgumentParser();p.add_argument('--minutes-ahead',type=int,default=7)
    p.add_argument('--minutes-long',type=int,default=3)
    p.add_argument('--url',required=True);args=p.parse_args()
    if args.minutes_ahead<6:p.error('Allow at least 6 minutes to test the five-minute lead time')
    account=connect();start=datetime.now(ZoneInfo('Europe/Moscow'))+timedelta(minutes=args.minutes_ahead)
    end=start+timedelta(minutes=args.minutes_long)
    subject='[DION TEST] Outlook → DION → локальный архив '+start.strftime('%H:%M')
    item=CalendarItem(account=account,folder=account.calendar,subject=subject,
        body=HTMLBody(f'Тестовая встреча с самим собой. Подключиться: {args.url}'),
        start=EWSDateTime.from_datetime(start),end=EWSDateTime.from_datetime(end),
        required_attendees=[Attendee(mailbox=Mailbox(email_address=required('EXCHANGE_EMAIL')))])
    item.save(send_meeting_invitations='SendToAllAndSaveCopy')
    item.refresh();event=appointment(item);JobStore().upsert(event)
    # Exchange can suppress invitations to the organizer. Send an explicit self-only
    # confirmation with an ICS attachment; the calendar item remains the trigger.
    def utc(d):return d.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    ics='\r\n'.join(['BEGIN:VCALENDAR','VERSION:2.0','PRODID:-//DION local test//RU','METHOD:PUBLISH',
        'BEGIN:VEVENT',f'UID:{item.uid}',f'DTSTAMP:{utc(datetime.now(timezone.utc))}',
        f'DTSTART:{utc(start)}',f'DTEND:{utc(end)}',f'SUMMARY:{subject}',f'URL:{args.url}',
        'END:VEVENT','END:VCALENDAR',''])
    message=Message(account=account,subject=subject,body=f'Тест автоматической записи встречи.\n{args.url}\nНачало: {start.isoformat()}',
                    to_recipients=[required('EXCHANGE_EMAIL')],attachments=[FileAttachment(name='meeting.ics',content=ics.encode(),content_type='text/calendar')])
    message.send_and_save()
    (DATA/'test-calendar.json').write_text(json.dumps(event,ensure_ascii=False,indent=2))
    print(json.dumps({'job':event['id'],'start':start.isoformat(),'end':end.isoformat(),'self_mail_sent':True},ensure_ascii=False),flush=True)

if __name__=='__main__':main()
