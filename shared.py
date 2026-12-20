import json
from lionlog import event, failed, elapsed
import time
import os
import re
import ctypes as c
import subprocess
import threading
import xbmcaddon
import xbmcvfs

ROOT = xbmcvfs.translatePath(xbmcaddon.Addon('plugin.audio.lionstream').getAddonInfo('profile'))
PROP = 'plugin.audio.lionstream.request'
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

def diagnostics(pipe):
    # Only emit fixed categories. Never persist raw output, paths or credentials.
    reasons=((b'expired','expired'), (b'already running','already_running'),
             (b'already in use','in_use'), (b'lock','lock'), (b'access denied','permission'),
             (b'permission','permission'), (b'api key','key'), (b'auth','auth'),
             (b'wasapi','wasapi'), (b'cache','cache'), (b'network','network'),
             (b'connect','connection'), (b'panic','panic'), (b'error','error'))
    seen=set()
    try:
        with pipe:
            while True:
                line=pipe.readline(4096)
                if not line:
                    break
                lower=line.lower()
                reason=next((v for pattern,v in reasons if pattern in lower),'other')
                if reason not in seen:
                    event('soloist.stderr',category=reason)
                    seen.add(reason)
    except OSError as exc:
        failed('soloist.diagnostic_error',exc)

def launch(daemon=False):
    exe = read('exe').decode()
    key = protect(read('key.bin'), True).decode()
    args = [exe, '-n', 'Lion Kodi', '-k', key, '-D', os.path.join(ROOT,'data'),
            '-C', os.path.join(ROOT,'cache'), '-z', '512']
    args += ['--ws','127.0.0.1:0','--initial-volume','100'] if daemon else ['--pair']
    event('soloist.launch',mode='session' if daemon else 'pair',cache_mb=512)
    proc=subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, creationflags=0x08000000)
    proc.drain=threading.Thread(target=diagnostics,args=(proc.stderr,),daemon=True)
    proc.drain.start()
    event('soloist.started',pid=proc.pid)
    return proc

def stop(proc):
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
            'Soloist exit code %s. Check the key, pairing and track availability.' % code)

def container():
    return 'caf' if read('format030')==b'caf' else 'wav'

def mime(path):
    return 'audio/x-caf' if path.endswith('.caf') else 'audio/wav'

def audio_item(path,row):
    import xbmcgui
    item=xbmcgui.ListItem(label=row[1],label2=row[2],path=path)
    item.setMimeType(mime(path))
    item.setContentLookup(False)
    item.setProperty('IsInternetStream','true')
    item.setProperty('IsPlayable','true')
    from metadata import apply
    apply(item,row)
    return item


def session_url(window,rows,index):
    # A resolver can run while Kodi is waiting on the service thread.
    # Return the already published endpoint without making a service request.
    try:
        ids,urls=json.loads(window.getProperty(PROP+'.routes') or 'null')
        if ids!=[row[0] for row in rows] or len(ids)!=len(urls):
            return ''
        path=urls[index]
        if re.fullmatch(r'http://127\.0\.0\.1:[0-9]+/[A-Za-z0-9_-]+\.(?:wav|caf)',path):
            return path
    except (ValueError,TypeError,IndexError):
        pass
    return ''
