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

def launch(track=None):
    exe = read('exe').decode()
    key = protect(read('key.bin'), True).decode()
    args = [exe, '-n', 'Lion Kodi', '-k', key, '-D', os.path.join(ROOT,'data'),
            '-C', os.path.join(ROOT,'cache'), '-z', '100']
    args += ['--single-track', 'spotify:track:' + track] if track else ['--pair']
    return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, creationflags=0x08000000)

def stop(proc):
    if proc and proc.poll() is None:
        proc.terminate()
        proc.wait(timeout=5)

def error(code):
    return ('This Soloist build has expired. Update Soloist.' if code == 10 else
            'Soloist exit code %s. Check the key, pairing and track availability.' % code)

def audio_item(path,row):
    import xbmcgui
    item=xbmcgui.ListItem(label=row[1],label2=row[2],path=path)
    item.setMimeType('audio/wav')
    item.setContentLookup(False)
    item.setProperty('IsInternetStream','true')
    item.setProperty('IsPlayable','true')
    tag=item.getMusicInfoTag()
    tag.setTitle(row[1])
    if row[2]:
        tag.setArtist(row[2])
    return item
