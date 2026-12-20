from options import cache_size
from lionlog import event, failed
import os
import re
import tempfile
from pi_runtime import BASE, EXE, DATA, Audio, SINK, environment, lock
import subprocess
import threading

ROOT = str(BASE)

def read(name):
    try:
        with open(os.path.join(ROOT, name), 'rb') as f:
            return f.read()
    except FileNotFoundError:
        return b''

def save(name, value):
    path = os.path.join(ROOT, name)
    with tempfile.NamedTemporaryFile(dir=ROOT,delete=False) as f:
        f.write(value)
    os.replace(f.name, path)
    event('profile.saved',field=name)

def track_id(value):
    m = re.fullmatch(r'(?:(?:https://open\.spotify\.com/(?:intl-[\w-]+/)?track/)|spotify:track:)?([a-zA-Z0-9]{22})(?:\?[^\s]*)?', value.strip())
    return m.group(1) if m else ''

class Soloist:
    """One owned process per pairing or playback session, never per track."""
    def __init__(self, spawn, release):
        self.spawn=spawn
        self.release=release
        self.proc=None

    def open(self, daemon=False):
        if self.proc is not None:
            raise RuntimeError('Soloist session already open')
        self.proc=self.spawn(daemon=daemon)
        return self.proc

    def close(self):
        proc,self.proc=self.proc,None
        if proc is not None:
            self.release(proc)


def launch(daemon=False):
    from diagnostics import diagnostics
    handle=lock()
    audio=Audio()
    proc=None
    try:
        args=[str(EXE), '-n', 'Lion Kodi', '-D', str(DATA), '-C', os.path.join(ROOT,'cache'),
              '-z', str(cache_size())]
        env=environment()
        if daemon:
            args += ['--verbose','--ws','127.0.0.1:0','--initial-volume','100']
            audio.open()
            env['PULSE_SINK']=SINK
        else:
            args += ['--pair']
        proc=subprocess.Popen(args,stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT,env=env,close_fds=True)
        proc.audio=audio
        proc.owner_lock=handle
        proc.drain=threading.Thread(target=diagnostics,args=(proc.stdout,),daemon=True)
        proc.drain.start()
        event('soloist.started',pid=proc.pid,mode='playback' if daemon else 'pair')
        return proc
    except BaseException:
        try:
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2)
        finally:
            try:audio.close()
            finally:handle.close()
        raise


def stop(proc):
    try:
        if proc.poll() is None:
            proc.terminate()
            try:proc.wait(timeout=.45)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1)
        event('soloist.stopped',code=proc.poll())
    except (OSError,subprocess.TimeoutExpired) as exc:
        failed('soloist.stop.error',exc)
    finally:
        try:proc.audio.close()
        finally:proc.owner_lock.close()
    proc.drain.join(.2)


def error(code):
    return ('This Soloist build has expired. Update Soloist.' if code == 10 else
            'Soloist exited (code %s). See lionstream.log.' % code)

