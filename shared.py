import json
from lionlog import event, failed, elapsed
import time
import os
import re
import ctypes as c
import subprocess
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

def launch(daemon=False):
    exe = read('exe').decode()
    key = protect(read('key.bin'), True).decode()
    args = [exe, '-n', 'Lion Kodi', '-k', key, '-D', os.path.join(ROOT,'data'),
            '-C', os.path.join(ROOT,'cache'), '-z', '512']
    args += ['--ws','127.0.0.1:0'] if daemon else ['--pair']
    event('soloist.launch',mode='session' if daemon else 'pair',cache_mb=512)
    proc=subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, creationflags=0x08000000)
    event('soloist.started',pid=proc.pid)
    return proc

def stop(proc):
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

def error(code):
    return ('This Soloist build has expired. Update Soloist.' if code == 10 else
            'Soloist exit code %s. Check the key, pairing and track availability.' % code)

def container():
    return 'wav' if read('container')==b'wav' else 'caf'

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
