from options import setting, cache_size
from lionlog import event, failed
import os
import re
import ctypes as c
import subprocess
import threading
import xbmcaddon
import xbmcvfs

ROOT = xbmcvfs.translatePath(xbmcaddon.Addon('plugin.audio.lionstream').getAddonInfo('profile'))
os.makedirs(ROOT, exist_ok=True)

def read(name):
    try:
        with open(os.path.join(ROOT, name), 'rb') as f:
            return f.read()
    except FileNotFoundError:
        return b''

def save(name, value):
    path = os.path.join(ROOT, name)
    with open(path + '.tmp', 'wb') as f:
        f.write(value)
    os.replace(path + '.tmp', path)
    event('profile.saved',field=name)

def track_id(value):
    m = re.fullmatch(r'(?:(?:https://open\.spotify\.com/(?:intl-[\w-]+/)?track/)|spotify:track:)?([a-zA-Z0-9]{22})(?:\?[^\s]*)?', value.strip())
    return m.group(1) if m else ''

class Blob(c.Structure):
    _fields_ = [('size', c.c_uint32), ('data', c.c_void_p)]

def protect(data, decrypt=False):
    buf = c.create_string_buffer(data)
    src, dst = Blob(len(data), c.addressof(buf)), Blob()
    api = c.windll.crypt32
    fn = api.CryptUnprotectData if decrypt else api.CryptProtectData
    if not fn(c.byref(src), None, None, None, None, 1, c.byref(dst)):
        raise RuntimeError('DPAPI')
    try:
        return c.string_at(dst.data, dst.size)
    finally:
        c.windll.kernel32.LocalFree(c.c_void_p(dst.data))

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
    from win_runtime import executable,EXE,provision
    path=executable()
    exe=str(path)
    if daemon:
        from instance import existing
        proc = existing(exe, read)
        if proc:
            proc.close()
            raise RuntimeError('Soloist is already running for this profile. Close it and retry.')
    key = protect(read('key.bin'), True).decode()
    args = [exe, '-n', 'Lion Kodi', '-D', os.path.join(ROOT,'data'),
            '-C', os.path.join(ROOT,'cache'), '-z', str(cache_size())]
    if path == EXE:
        if read('native_key')!=b'1':
            provision(key)
    else:
        # Keep the 0.4.6 invocation for older, independently installed receivers.
        args.extend(['-k',key])
    endpoint=setting('direct_endpoint').strip()
    if daemon and endpoint:
        args.extend(['--audio-device',endpoint])
    args += ['--verbose','--ws','127.0.0.1:0'] if daemon else ['--pair']
    from diagnostics import diagnostics
    event('soloist.launch',mode='session' if daemon else 'pair',cache_mb=cache_size(),
          pid_file=os.path.isfile(os.path.join(ROOT,'data','soloist.pid')),
          port_file=os.path.isfile(os.path.join(ROOT,'data','ws.port')))
    proc=subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, creationflags=0x08000000)
    proc.drain=threading.Thread(target=diagnostics,args=(proc.stdout,key),daemon=True)
    try:
        proc.drain.start()
    except Exception:
        del proc.drain
        stop(proc)
        raise
    event('soloist.started',pid=proc.pid)
    return proc

def stop(proc):
    if getattr(proc, 'reused', False):
        proc.close()
        return
    if proc and proc.poll() is not None:
        event('soloist.exit',pid=proc.pid,code=proc.returncode)
    if proc and proc.poll() is None:
        try:
            event('soloist.terminate',pid=getattr(proc,'pid',None))
            proc.terminate()
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            event('soloist.kill')
            proc.kill()
            proc.wait(timeout=1)
        except OSError as exc:
            failed('soloist.stop.error',exc)
            if proc.poll() is None:
                raise
        finally:
            event('soloist.stopped',code=proc.poll())

    if proc and hasattr(proc,'drain'):
        proc.drain.join(.2)

def error(code):
    return ('This Soloist build has expired. Update Soloist.' if code == 10 else
            'Soloist exited (code %s). See lionstream.log.' % code)

