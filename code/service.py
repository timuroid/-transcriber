"""Run one panel and scheduler per private data directory."""
import fcntl
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

import requests

from integration_config import DATA, PROJECT
from local_archive import LocalArchive
from service_profile import commission, ews_endpoint, login_password, prepare_data, profile


def stop_on_signal(signum, frame):
    raise KeyboardInterrupt


def start(children, script, *args):
    child = subprocess.Popen([sys.executable, str(PROJECT / 'code' / script), *args], start_new_session=True)
    children.append(child)


def wait_ready(children, port, seconds=90):
    deadline = time.monotonic() + seconds
    with requests.Session() as client:
        client.trust_env = False
        while time.monotonic() < deadline:
            if any(child.poll() is not None for child in children):
                raise RuntimeError('Component stopped during startup')
            try:
                if client.get(f'http://127.0.0.1:{port}/health', timeout=2).ok:
                    return
            except requests.RequestException:
                pass
            time.sleep(1)
    raise TimeoutError('Panel did not become ready')


def validate_server():
    mode = profile()
    if mode == 'local':
        return
    if not 16 <= len(login_password()) <= 1024:
        raise ValueError('Configure a password between 16 and 1024 characters')
    if mode != 'production':
        return
    if os.getenv('EXCHANGE_URL'):
        ews_endpoint()
    from pipeline import ensure_speaker_model, meeting_asr_backend
    ensure_speaker_model()
    asr_backend = meeting_asr_backend()
    if asr_backend == 'gigaam':
        from gigaam_asr import gigaam_weights

        gigaam_weights()
    else:
        directory = Path(os.getenv('ASR_MODEL', ''))
        if not directory.is_absolute() or not all(
            (directory / name).is_file() for name in ('model.bin', 'config.json', 'tokenizer.json', 'vocabulary.txt')
        ):
            raise ValueError('ASR_MODEL must be an absolute path to prepared Whisper CTranslate2 weights')
    if not shutil.which('ffmpeg'):
        raise ValueError('ffmpeg is required')
    if not os.getenv('MEETING_BROWSER_CHANNEL', 'chrome'):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            if not Path(playwright.chromium.executable_path).is_file():
                raise ValueError('Install the Playwright Chromium browser before starting')


def run():
    children = []
    try:
        validate_server()
        prepare_data()
        LocalArchive()
        if commission():
            from commission_demo import seed_demo
            seed_demo()
        start(children, 'admin_server.py')
        wait_ready(children, int(os.getenv('ADMIN_PORT', '8784')))
        if not commission():
            start(children, 'integration.py', 'run')
        print(f'Meeting service running ({profile()}).', flush=True)
        while True:
            if any(child.poll() is not None for child in children):
                raise RuntimeError('Component stopped; inspect preceding output')
            time.sleep(2)
    except KeyboardInterrupt:
        pass
    finally:
        for child in reversed(children):
            try:
                os.killpg(child.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        for child in reversed(children):
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait()


def main():
    signal.signal(signal.SIGTERM, stop_on_signal)
    with (DATA / '.service.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SystemExit('Another service instance is using this data directory') from exc
        run()


if __name__ == '__main__':
    main()
