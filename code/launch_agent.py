"""Install the local meeting service as a macOS user LaunchAgent."""
import argparse
import os
import plistlib
import subprocess
import sys
from pathlib import Path
from integration_config import PROJECT

LABEL='local.meeting-transcriber.agent'
PLIST=Path.home()/'Library'/'LaunchAgents'/f'{LABEL}.plist'
LOG=Path.home()/'Library'/'Logs'/'dion-meetings.log'
DOMAIN=f'gui/{os.getuid()}'


def definition():
    return {'Label':LABEL,
            'ProgramArguments':[str(Path(sys.executable).absolute()),str(PROJECT/'code/service.py')],
            'WorkingDirectory':str(Path.home()),
            'EnvironmentVariables':{'PATH':'/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin',
                                    'PYTHONUNBUFFERED':'1'},
            'StandardOutPath':str(LOG),
            'StandardErrorPath':str(LOG),
            'RunAtLoad':True,'KeepAlive':True,'ThrottleInterval':30,
            'LimitLoadToSessionType':'Aqua'}


def installed():
    result=subprocess.run(['launchctl','print',f'{DOMAIN}/{LABEL}'],capture_output=True,text=True)
    return result.returncode==0


def main():
    if sys.platform!='darwin':raise SystemExit('LaunchAgent requires macOS')
    parser=argparse.ArgumentParser()
    parser.add_argument('command',choices=['install','restart','status','uninstall'])
    args=parser.parse_args()
    if args.command=='status':
        result=subprocess.run(['launchctl','print',f'{DOMAIN}/{LABEL}'],capture_output=True,text=True)
        if result.returncode:
            print('not loaded')
        else:
            state=next((line.strip().split(' = ',1)[1] for line in result.stdout.splitlines()
                        if line.startswith('\tstate = ')),'unknown')
            print(state)
        return
    if args.command=='restart':
        if not installed():raise SystemExit('LaunchAgent is not installed')
        subprocess.run(['launchctl','kickstart','-k',f'{DOMAIN}/{LABEL}'],check=True)
        print('LaunchAgent restarted')
        return
    if args.command=='uninstall':
        if installed():subprocess.run(['launchctl','bootout',f'{DOMAIN}/{LABEL}'],check=True)
        if PLIST.exists():PLIST.unlink()
        print('LaunchAgent removed; private data remains')
        return
    PLIST.parent.mkdir(parents=True,exist_ok=True)
    LOG.parent.mkdir(parents=True,exist_ok=True)
    LOG.touch(exist_ok=True)
    LOG.chmod(0o600)
    wanted=plistlib.dumps(definition())
    if PLIST.exists() and PLIST.read_bytes()!=wanted:
        if installed():subprocess.run(['launchctl','bootout',f'{DOMAIN}/{LABEL}'],check=True)
    PLIST.write_bytes(wanted)
    if not installed():subprocess.run(['launchctl','bootstrap',DOMAIN,str(PLIST)],check=True)
    print('LaunchAgent installed and loaded')


if __name__=='__main__':main()
