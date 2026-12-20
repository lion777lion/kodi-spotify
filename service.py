"""Kodi service. Callbacks record state only, all transport commands run in play_page."""
import json
import sys
import time
import xbmc
from lionlog import event, failed, start_session
from shared import blocked, reset_failure, playback_failure
from local_control import Server
from queueplayer import play_page


class Observer(xbmc.Monitor):
    busy=False
    paused=False
    stopped_at=av_started=0.0

    def begin(self):
        self.paused=False
        self.stopped_at=self.av_started=0.0
        self.modes={}
        self.prefetch=False
        self.busy=True

    def set_pause(self,value,origin):
        if self.busy and self.paused!=value:
            self.paused=value
            event('kodi.pause',enabled=value,origin=origin)

    def onNotification(self,sender,method,data):
        if not self.busy:
            return
        if method=='Player.OnPropertyChanged':
            try:
                update=json.loads(data)
                if update.get('player',{}).get('playerid')!=xbmc.PLAYLIST_MUSIC:
                    return
                props=update.get('property',{})
                if not isinstance(props,dict):
                    return
            except (ValueError,TypeError,AttributeError):
                return
            if props.get('repeat') in ('one','all','off'):
                self.modes['repeat']=props['repeat']
            if isinstance(props.get('shuffled'),bool):
                self.modes['shuffled']=props['shuffled']
        elif method=='Player.OnStop':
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
            else:
                self.paused=False
        elif method in ('Player.OnPause','Player.OnResume'):
            self.set_pause(method=='Player.OnPause','notification')
        elif method not in ('Player.OnAVChange','Playlist.OnClear','Playlist.OnRemove'):
            return
        event('kodi.notification',method=method)


class PlaybackEvents(xbmc.Player):
    def __init__(self,monitor):
        super().__init__()
        self.monitor=monitor

    def onQueueNextItem(self):
        if self.monitor.busy:
            self.monitor.prefetch=True
            event('kodi.prefetch')

    def onAVStarted(self):
        if self.monitor.busy:
            self.monitor.av_started=time.monotonic()
            self.monitor.stopped_at=0.0

    def onPlayBackPaused(self):
        self.monitor.set_pause(True,'player')

    def onPlayBackResumed(self):
        self.monitor.set_pause(False,'player')


def run():
    start_session()
    event('service.start',python=sys.version_info.minor)
    monitor=Observer()
    # Keep Kodi callbacks registered for the whole service lifetime.
    player=PlaybackEvents(monitor)
    server=Server()
    reset_failure()
    server.start()
    try:
        while not monitor.waitForAbort(.05):
            req=server.control.take()
            if req is None:
                continue
            monitor.begin()
            try:
                if req.cancel.is_set() or blocked():
                    req.interrupt()
                    continue
                play_page(req,monitor)
            except Exception as exc:
                failed('service.failure',exc)
                msg='CABLE Output was not found.' if isinstance(exc,LookupError) else 'Playback failed (%s).'%type(exc).__name__
                if not req.ready.is_set():
                    req.reject(msg)
                elif not req.cancel.is_set():
                    playback_failure(msg)
            finally:
                monitor.busy=False
                server.control.done(req)
                event('service.idle')
    finally:
        server.close()
        del player
        event('service.exit')


if sys.platform=='win32':
    run()
