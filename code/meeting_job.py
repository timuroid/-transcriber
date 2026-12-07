"""One isolated meeting: join, disk recording, local ASR, built-in archive."""
import base64
from contextlib import contextmanager
import os
import select
import subprocess
import sys
import time
from playwright.sync_api import TimeoutError as BrowserTimeout, sync_playwright
from integration_config import DATA
from job_store import JobStore
from mailbox_store import MailboxStore
from settings_store import SettingsStore
from meeting_services import get_adapter
from pipeline import meeting_asr_backend, transcribe_file
from two_guest_test import inspect_audio
from local_archive import LocalArchive,export_transcript

@contextmanager
def virtual_display(enabled):
    """Provide a private X display for a browser without a physical screen."""
    if not enabled:
        yield None
        return

    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, 'rb') as ready:
        try:
            display = subprocess.Popen(
                ['Xvfb', '-displayfd', str(write_fd), '-screen', '0', '1280x720x24',
                 '-nolisten', 'tcp', '-ac'],
                pass_fds=(write_fd,),
            )
        finally:
            os.close(write_fd)
        try:
            if not select.select([ready], [], [], 10)[0]:
                raise RuntimeError('Xvfb did not start')
            number = ready.readline().strip()
            if not number.isdigit():
                raise RuntimeError('Xvfb did not provide a display number')
            yield ':' + number.decode('ascii')
        finally:
            display.terminate()
            try:
                display.wait(timeout=5)
            except subprocess.TimeoutExpired:
                display.kill()
                display.wait()


def record(job, store, output, *, background_webex=False):
    event=job['event'];adapter=get_adapter(event['url']);recording=output/'received.webm'
    if recording.exists():raise RuntimeError('Existing recording must be recovered separately')
    grace=int(os.getenv('MEETING_EMPTY_GRACE_SECONDS','60'))
    max_seconds=int(os.getenv('MEETING_MAX_SECONDS','14400'))
    headless = background_webex or os.getenv('MEETING_HEADLESS', 'false') == 'true'
    dion = adapter.id == 'dion'
    with virtual_display(dion and headless and sys.platform == 'linux') as display, \
            recording.open('xb') as audio, sync_playwright() as p:
        browser_args=['--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream','--autoplay-policy=no-user-gesture-required']
        if background_webex:
            browser_args.append('--mute-audio')
        browser=p.chromium.launch(channel=os.getenv('MEETING_BROWSER_CHANNEL','chrome') or None,
            headless=headless and display is None, args=browser_args,
            env={**os.environ, 'DISPLAY': display} if display else None)
        try:
            ctx=browser.new_context(locale='ru-RU' if dion else None)
            adapter.grant_media_permissions(ctx,event['url'])
            def chunk(source, data):
                audio.write(base64.b64decode(data,validate=True));audio.flush()
            ctx.expose_binding('__meetingAudioChunk',chunk)
            adapter.configure_recorder(ctx,event['url']);page=ctx.new_page()
            def before_enter(page):
                while True:
                    current=store.get(job['id'])
                    if current['state']=='cancelled':raise InterruptedError('Meeting cancelled')
                    if event.get('mailbox_id') and not MailboxStore().get(event['mailbox_id'])['enabled']:
                        raise InterruptedError('Mailbox paused before entry')
                    early=60 if background_webex else int(os.getenv('JOIN_EARLY_SECONDS','300'))
                    target=current['event']['start']-early
                    remaining=target-time.time()
                    if remaining<=0:return
                    page.wait_for_timeout(min(1000,remaining*1000))
            bot_name = SettingsStore().bot_name()
            if background_webex:
                before_enter(page)
                submitted = False

                def mark_submit(page):
                    nonlocal submitted
                    before_enter(page)
                    submitted = True

                while True:
                    try:
                        adapter.join_guest(page,event['url'],bot_name,before_enter=mark_submit,
                                           password=job.get('meeting_password'),lobby_timeout_ms=480_000)
                        break
                    except BrowserTimeout:
                        current = store.get(job['id'])
                        if submitted or time.time() >= min(current['event']['end'], current['event']['start'] + 300):
                            raise
                        print("Webex guest form not ready; retrying before joining", flush=True)
                        before_enter(page)
            else:
                adapter.join_guest(page,event['url'],bot_name,before_enter=before_enter,
                                   password=job.get('meeting_password'))
            joined=time.time();store.update(job['id'],'recording',actual_join=joined)
            media=adapter.media_target(page)
            adapter.set_microphone(page, False)
            media.evaluate('window.__meetingRecorder.start()')
            print('Recorder joined and started',flush=True)
            seen=False;empty_since=None;reason='hard_limit'
            while time.time()-joined<max_seconds:
                current=store.get(job['id']);event=current['event']
                if current['state']=='cancelled':reason='meeting_cancelled';break
                state=adapter.meeting_state(page)
                if state['ended']:reason='room_closed';break
                if state['others']:
                    seen=True;empty_since=None
                elif seen and time.time()>=event['start']:
                    empty_since=empty_since or time.time()
                    if time.time()-empty_since>=grace:reason='participants_left';break
                if time.time()>=event['end']+int(os.getenv('MEETING_OVERRUN_SECONDS','900')):
                    reason='scheduled_end_limit';break
                page.wait_for_timeout(1000)
            if not page.is_closed():
                try:media.evaluate('window.__meetingRecorder.stop()')
                except Exception:pass
            store.update(job['id'],stop_reason=reason)
            print('Recording stopped:',reason,flush=True)
        finally:browser.close()
    if store.get(job['id'])['state']=='cancelled':
        raise InterruptedError('Meeting rejected during recording')
    return recording

def main():
    key=sys.argv[1];store=JobStore();job=store.get(key,include_password=True)
    output=DATA/key;output.mkdir(exist_ok=True)
    try:
        background_webex = (get_adapter(job['event']['url']).id == 'webex'
                            and os.getenv('MEETING_WEBEX_HEADLESS','false').lower() == 'true')
        if background_webex:
            print("Headless Webex; transcription after recording runs locally", flush=True)
        recording=record(job,store,output,background_webex=background_webex)
        duration,peak=inspect_audio(recording)
        print(f'Received audio: {duration:.1f}s, peak {peak:.1f} dB',flush=True)
        if peak<=-50:store.update(key,'empty');return
        store.update(key,'transcribing')
        speakers=int(os.environ['ASR_NUM_SPEAKERS']) if os.getenv('ASR_NUM_SPEAKERS') else None
        result=transcribe_file(recording,output,model_name=os.getenv('ASR_MODEL','small'),
                               num_speakers=speakers,backend=meeting_asr_backend())
        if not result['utterances']:store.update(key,'empty');return
        path=export_transcript(job['event'],result,output)
        store.update(key,'indexing')
        LocalArchive().index(job['event'],path.read_text(encoding='utf-8'),result)
        store.update(key,'indexed',document_id=key,error=None)
        print('Transcript indexed in local archive:',key,flush=True)
    except InterruptedError:
        store.update(key,'cancelled',stop_reason='cancelled_before_entry')
    except Exception as exc:
        store.update(key,'error',error=f'{type(exc).__name__}: processing failed; inspect local artifacts')
        print('Job failed:',type(exc).__name__,flush=True)
        raise

if __name__=='__main__':main()
