"""Move the existing private test mailbox into the managed review queue once."""
import secrets
from datetime import datetime, timedelta, timezone
from exchangelib import EWSDateTime
from integration_config import PROJECT, required
from calendar_source import connect
from mailbox_store import MailboxStore
from user_store import BUILTIN_ADMIN


def main():
    values={'email':required('EXCHANGE_EMAIL').strip().lower(),
            'username':required('EXCHANGE_USERNAME'),
            'password':required('EXCHANGE_PASSWORD'),
            'ews_url':required('EXCHANGE_URL')}
    store=MailboxStore()
    existing=next((m for m in store.list() if m['email']==values['email']),None)
    if not existing:
        account=connect(values)
        since=EWSDateTime.from_datetime(datetime.now(timezone.utc)-timedelta(days=1))
        list(account.inbox.filter(datetime_received__gte=since).only('subject')[:1])
        project_id='local:' + secrets.token_hex(16)
        store.add(project_id=project_id,owner_id=BUILTIN_ADMIN,**values)
    env_path=PROJECT/'.env'
    raw=env_path.read_text()
    lines=raw.splitlines()
    matches=[i for i,line in enumerate(lines) if line.startswith('LEGACY_ACCOUNT_ENABLED=')]
    if len(matches)>1:
        raise RuntimeError('Multiple LEGACY_ACCOUNT_ENABLED entries require manual review')
    if matches:lines[matches[0]]='LEGACY_ACCOUNT_ENABLED=false'
    else:lines.append('LEGACY_ACCOUNT_ENABLED=false')
    env_path.write_text('\n'.join(lines)+'\n')
    env_path.chmod(0o600)
    print('Existing mailbox is managed; the legacy test poller is disabled. Restart the service.')


if __name__=='__main__':main()
