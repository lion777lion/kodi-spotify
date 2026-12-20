"""Install the official Windows x64 receiver in this Kodi profile only."""
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path
from shared import ROOT,read,save,protect
from lionlog import event,failed

URL='https://soloist-builds.spotifycdn.com/soloist_release_windows_x86_64.zip'
BIN=Path(ROOT)/'bin'
EXE=BIN/'soloist.exe'
HIDDEN=0x08000000


def executable():
    path=read('exe').decode('utf-8')
    return Path(path) if path and Path(path).is_file() else EXE


def version(path):
    result=subprocess.run([str(path),'--version'],stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=10,creationflags=HIDDEN)
    match=re.search(rb'build\s+(\d{10})',result.stdout)
    if result.returncode or not match:
        raise RuntimeError('Cannot verify the Soloist build. Use Update Soloist.')
    return int(match[1])


def download(directory,monitor):
    archive=directory/'download.zip'
    start=time.monotonic()
    with urllib.request.urlopen(URL,timeout=15) as src,archive.open('wb') as dest:
        if not src.geturl().startswith('https://soloist-builds.spotifycdn.com/'):
            raise RuntimeError('Unexpected download destination.')
        while True:
            if monitor.abortRequested() or time.monotonic()-start>120:
                raise RuntimeError('Soloist download interrupted.')
            chunk=src.read(262144)
            if not chunk:break
            if dest.tell()+len(chunk)>128*1024**2:
                raise RuntimeError('Unexpected download size.')
            dest.write(chunk)
    path=directory/'soloist.exe'
    with zipfile.ZipFile(archive) as z:
        info=z.getinfo('soloist.exe')
        if not 128<info.file_size<=256*1024**2:
            raise RuntimeError('Unexpected Soloist binary size.')
        with z.open(info) as src,path.open('wb') as dest:
            shutil.copyfileobj(src,dest)
    with path.open('rb') as f:
        header=f.read(64)
        f.seek(int.from_bytes(header[60:64],'little'))
        if header[:2]!=b'MZ' or f.read(6)!=b'PE\x00\x00\x64\x86':
            raise RuntimeError('Expected a Windows x64 executable.')
    return path


def install(monitor):
    BIN.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=str(BIN)) as tmp:
        directory=Path(tmp)
        candidate=download(directory,monitor)
        stamp=version(candidate)
        if time.time()>=stamp+90*86400:
            raise RuntimeError('Downloaded Soloist is expired. Check your system clock.')
        from local_control import call
        if call('busy'):
            raise RuntimeError('Stop Lion Stream before updating.')
        if EXE.exists():
            try:current=version(EXE)
            except (OSError,RuntimeError,subprocess.SubprocessError):current=0
            if current>stamp:
                raise RuntimeError('A newer Soloist build is already installed.')
            if current and current<stamp:
                shutil.copyfile(EXE,directory/'previous.exe')
                os.replace(directory/'previous.exe',BIN/'previous.exe')
        os.replace(candidate,EXE)
        save('exe',str(EXE).encode())
        event('runtime.installed',build=stamp)


def provision(key):
    data=Path(ROOT)/'data'
    data.mkdir(exist_ok=True)
    result=subprocess.run([str(EXE),'setup-api-key','--data-dir',str(data)],
        input=(key+'\n').encode(),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
        timeout=10,creationflags=HIDDEN)
    if result.returncode:
        raise RuntimeError('Soloist could not save the key. Stop playback and check the API key.')
    save('native_key',b'1')


def configure(key):
    encrypted=protect(key.encode())
    if executable()==EXE:
        provision(key)
    save('key.bin',encrypted)


def maintenance(monitor):
    if not read('key.bin') or monitor.abortRequested():return
    try:
        path=executable()
        if path.is_file():
            try:
                stamp=version(path)
            except RuntimeError:
                event('runtime.version_error')
                return
            if time.time()<stamp+76*86400:return
        install(monitor)
    except Exception as exc:
        failed('runtime.update_failed',exc)
