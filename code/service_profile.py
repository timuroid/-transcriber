"""Configuration for local work, corporate deployment and commission review."""
import os
from pathlib import Path
from urllib.parse import urlsplit

from integration_config import DATA


DEMO_OWNER = 'commission-demo'
DEMO_USER = {'id': DEMO_OWNER, 'login': 'commission', 'role': 'user',
             'display_name': 'Комиссия по цифровым проектам'}


def profile():
    value = os.getenv('MEETING_PROFILE', 'local').strip().lower()
    if value not in ('local', 'commission', 'production'):
        raise ValueError('MEETING_PROFILE must be local, commission or production')
    return value


def commission():
    return profile() == 'commission'


def login_password():
    file = os.getenv('ADMIN_PASSWORD_FILE')
    if file:
        return Path(file).read_text(encoding='utf-8').rstrip('\r\n')
    if profile() != 'local':
        return os.getenv('ADMIN_PASSWORD', '')
    return os.getenv('ADMIN_PASSWORD') or os.getenv('PANEL_PASSWORD', '')


def ews_endpoint(value=None):
    endpoint = os.getenv('EXCHANGE_URL', '').strip()
    parsed = urlsplit(endpoint)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
            or parsed.fragment or parsed.query or parsed.path.lower() != '/ews/exchange.asmx'):
        raise ValueError('Настройте корпоративный HTTPS-адрес Exchange EWS на сервере')
    if value is not None and value != endpoint:
        raise ValueError('Используйте адрес Exchange, настроенный на сервере')
    return endpoint


def prepare_data():
    marker = DATA / '.commission-only'
    if not commission():
        if marker.exists():
            raise ValueError('Commission data requires MEETING_PROFILE=commission')
        return
    # Server modes use the single private data directory; disallow store overrides in a demo.
    if any(os.getenv(key) for key in (
        'ARCHIVE_STORE_PATH', 'JOB_STORE_PATH', 'JOB_SECRET_KEY_PATH', 'USER_STORE_PATH',
        'MAILBOX_STORE_PATH', 'MAILBOX_KEY_PATH', 'MANUAL_ARCHIVE_STORE_PATH', 'SETTINGS_STORE_PATH',
    )):
        raise ValueError('Separate store paths are not supported in the commission profile')
    if not marker.is_file():
        entries = {item.name for item in DATA.iterdir()}
        if entries - {'.service.lock'}:
            raise ValueError('The commission profile requires an empty, separate data directory')
        marker.touch(mode=0o600, exist_ok=False)
