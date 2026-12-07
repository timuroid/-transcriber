"""Load private local configuration without logging credentials."""
import os
from pathlib import Path
from dotenv import load_dotenv

PROJECT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT / '.env')
DATA = Path(os.getenv('MEETING_DATA_DIR') or PROJECT / 'project_files' / 'automation')
DATA.mkdir(parents=True, exist_ok=True)
DATA.chmod(0o700)

def required(name):
    value = os.environ.get(name)
    if not value:
        raise ValueError(f'{name} must be configured in private environment')
    return value

def comma_values(name):
    return [s.strip() for s in os.environ.get(name, '').split(',') if s.strip()]
