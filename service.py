import sys
import time
import xbmc
import xbmcgui as gui
from shared import *
from bridge import Bridge
from cable import device

def notify(text):
    gui.Dialog().notification('Lion Stream', text, time=6000)

def playing(player, url):
    try:
        return player.isPlaying() and player.getPlayingFile().split('|')[0] == url
    except RuntimeError:
        return False

def test(tid, window, monitor):
    device()
    player = xbmc.Player()
    stream = Bridge()
    proc = None
    try:
        item = gui.ListItem(label='Lion Stream • Spotify', path=stream.url)
        item.setMimeType('audio/wav')
        item.setContentLookup(False)
        item.setProperty('IsInternetStream','true')
        item.getMusicInfoTag().setTitle('Lion Stream • Spotify')
        player.play(stream.url, item)
        start = time.monotonic()
        heard = False
        warned = False
        since = None
        while not monitor.waitForAbort(.1):
            now = time.monotonic()
            if window.getProperty(PROP) == 'stop':
                window.clearProperty(PROP)
                break
            if stream.failure:
                notify('Ошибка VB-CABLE: '+stream.failure)
                break
            if not proc:
                if stream.last and playing(player,stream.url):
                    proc = launch(tid)
                    since = now
                elif now-start > 25:
                    notify('Kodi не открыл поток WAV за 25 секунд.')
                    break
                continue
            if not playing(player,stream.url) or now-stream.last > 6:
                break
            code = proc.poll()
            if code is not None:
                if code:
                    notify(error(code))
                elif not heard:
                    notify('Нет сигнала на CABLE Output.')
                else:
                    monitor.waitForAbort(1)
                break
            if stream.signal and not heard:
                heard = True
                notify('Kodi открыл WAV. На CABLE Output есть сигнал.')
            if not heard and now-since > 12 and not warned:
                notify("Нет сигнала. В микшере направь Soloist в CABLE Input.")
                warned = True
            if not heard and now-since > 60:
                break
    finally:
        try:
            stop(proc)
        finally:
            stream.close()
            if playing(player,stream.url):
                player.stop()

if sys.platform == 'win32':
    win = gui.Window(10000)
    mon = xbmc.Monitor()
    win.clearProperty(PROP)
    win.clearProperty(PROP+'.busy')
    try:
        while not mon.waitForAbort(.2):
            win.setProperty(PROP+'.alive', str(time.time()))
            request = win.getProperty(PROP)
            if request:
                win.clearProperty(PROP)
                if request.startswith("[") or track_id(request) == request:
                    win.setProperty(PROP+'.busy','1')
                    try:
                        if request.startswith("["):
                            from queueplayer import play_page
                            play_page(request,win,mon,notify)
                        else:
                            test(request,win,mon)
                    except LookupError:
                        notify('Не найден CABLE Output (VB-Audio).')
                    except Exception as exc:
                        notify('Ошибка запуска: '+type(exc).__name__)
                    finally:
                        win.clearProperty(PROP+'.busy')
    finally:
        win.clearProperty(PROP+'.alive')
