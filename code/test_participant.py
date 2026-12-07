"""Transmit a synthetic WAV at the scheduled start, then leave the DION room."""
import argparse
import time
import subprocess
from pathlib import Path
from playwright.sync_api import sync_playwright
from integration_config import DATA
from job_store import JobStore
from meeting_services import get_adapter

def main():
    p=argparse.ArgumentParser();p.add_argument('--job',required=True)
    p.add_argument('--audio',required=True,type=Path);p.add_argument('--seconds',type=int,default=36)
    args=p.parse_args();job=JobStore().get(args.job,include_password=True);event=job['event']
    output=DATA/args.job;output.mkdir(exist_ok=True)
    wav=output/'test-source.wav'
    subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-y','-i',str(args.audio),'-ac','2','-ar','48000',str(wav)],check=True)
    while time.time()<event['start']-12:time.sleep(min(1,event['start']-12-time.time()))
    adapter=get_adapter(event['url'])
    with sync_playwright() as pw:
        browser=pw.chromium.launch(channel='chrome',headless=False,args=[
            '--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream',f'--use-file-for-fake-audio-capture={wav}'])
        try:
            ctx=browser.new_context();adapter.grant_media_permissions(ctx,event['url']);page=ctx.new_page()
            adapter.join_guest(page,event['url'],'Тестовый диктор',password=job.get('meeting_password'))
            while time.time()<event['start']:page.wait_for_timeout(200)
            adapter.set_microphone(page,True);print('Synthetic audio started',flush=True)
            page.wait_for_timeout(args.seconds*1000);adapter.set_microphone(page,False)
        finally:browser.close()
    print('Synthetic participant left the meeting',flush=True)

if __name__=='__main__':main()
