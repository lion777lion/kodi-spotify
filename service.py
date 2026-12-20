from lionlog import event, failed, elapsed
import json
import sys
import time
import xbmc
import xbmcgui as gui
from shared import PROP, BLOCKED, playback_failure
from queueplayer import play_page

def notify(text):
    event('service.notification',kind='timeout' if 'did not' in text else 'playback')
    gui.Dialog().notification('Lion Stream',text,time=6000)

class Observer(xbmc.Monitor):
    stopped_at=0.0
    av_started=0.0
    busy=False
    def onNotification(self,sender,method,data):
        if method in ('Player.OnPlay','Player.OnAVStart','Player.OnAVChange','Player.OnPause',
                      'Player.OnResume','Player.OnStop','Player.OnSpeedChanged',
                      'Playlist.OnClear','Playlist.OnAdd','Playlist.OnRemove') and self.busy:
            if method=='Player.OnStop':
                try:
                    ended=json.loads(data).get('end',False)
                except (ValueError,TypeError,AttributeError):
                    ended=False
                if not ended:
                    self.stopped_at=time.monotonic()
                event('kodi.stop',ended=bool(ended))
            elif method in ('Player.OnPlay','Player.OnAVStart'):
                self.stopped_at=0.0
                if method=='Player.OnAVStart':
                    self.av_started=time.monotonic()
            if method=='Playlist.OnAdd':
                return
            event('kodi.notification',method=method)

if sys.platform=='win32':
    event('service.start',python=sys.version_info.minor)
    win=gui.Window(10000)
    mon=Observer()
    win.clearProperty(PROP)
    win.clearProperty(PROP+'.busy')
    win.clearProperty(PROP+'.routes')
    win.clearProperty(BLOCKED)
    try:
        while not mon.waitForAbort(.15):
            win.setProperty(PROP+'.alive',str(time.time()))
            request=win.getProperty(PROP)
            if not request:
                continue
            event('service.request',kind='queue' if request.startswith('[') else 'stop')
            win.clearProperty(PROP)
            if not request.startswith('['):
                continue
            mon.busy=True
            mon.av_started=0.0
            win.setProperty(PROP+'.busy','1')
            reply=''
            try:
                reply=PROP+'.response.'+json.loads(request)[2]
                if win.getProperty(BLOCKED):
                    win.setProperty(reply,'Playback stopped.')
                    event('service.suppressed')
                    continue
                play_page(request,win,mon,notify)
            except Exception as exc:
                failed('service.failure',exc)
                msg='CABLE Output was not found.' if isinstance(exc,LookupError) else 'Playback failed (%s).'%type(exc).__name__
                if reply and not win.getProperty(reply+'.sent'):
                    win.setProperty(reply,msg)
                else:
                    playback_failure(win,msg)
            finally:
                if reply:
                    win.clearProperty(reply+'.sent')
                mon.busy=False
                win.clearProperty(PROP+'.busy')
                event('service.idle')
    finally:
        win.clearProperty(PROP+'.alive')
        event('service.exit')
