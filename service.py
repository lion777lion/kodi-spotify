"""Own the local Soloist session independently of the modal skin window."""
import sys
import platform
import threading
from pi_runtime import maintenance
import time
import xbmc
import xbmcgui
from lionlog import event, failed, start_session
from local_control import Server
from direct import Player
from sources import Loader


def notice(message):
    xbmcgui.Dialog().notification('Lion Stream',message,time=4500)


def run():
    home=xbmcgui.Window(10000)
    home.clearProperty('LS.Active')
    active=False
    start_session()
    monitor=xbmc.Monitor()
    server=Server()
    server.start()
    event('service.start',python=sys.version_info.minor)
    control=server.control
    loader=Loader(control,notice)
    player=None
    class KodiPlayback(xbmc.Player):
        def onPlayBackStarted(self):
            control.stop()
    kodi=KodiPlayback()
    update=None
    next_check=time.monotonic()+15
    try:
        while not monitor.waitForAbort(.05):
            if control.room and kodi.isPlaying():
                control.stop()
            if (not control.room and not control.pending and not player and
                    time.monotonic()>=next_check and not kodi.isPlaying()):
                next_check=time.monotonic()+86400
                if update is None or not update.is_alive():
                    update=threading.Thread(target=maintenance,args=(monitor,),daemon=True)
                    update.start()
            loader.tick()
            with control.lock:
                now=time.monotonic()
                expired=control.pending and now-control.pending.seen>8
                if expired:control.pending=None
                r=control.room
                if r:
                    if r.window and now-r.seen>8:
                        r.window=None
                        r.attached=False
                    if r.closed or (not r.window and r.snapshot and
                                    r.snapshot['status']=='idle' and r.commands.empty()):
                        control.room=r=None
            if expired:notice('Player window unavailable. Check Lion Material.')
            if player and player.room is not r:
                player.halt()
                player=None
            if not r:
                if active:
                    home.clearProperty('LS.Active')
                    active=False
                continue
            try:
                if not player:
                    player=Player(r,notice)
                    player.start()
                player.tick()
            except Exception as exc:
                failed('direct.failure',exc)
                if player:player.halt()
                else:r.closed=True
                notice(str(exc) if isinstance(exc,RuntimeError) else 'Playback failed. Check the Lion Stream log.')
            if player:
                r.snapshot=player.snapshot()
            live=bool(player and player.proc and (player.mode in ('playing','paused') or
                      (active and player.mode=='buffering')))
            if live!=active:
                if live:home.setProperty('LS.Active','true')
                else:home.clearProperty('LS.Active')
                active=live
    finally:
        home.clearProperty('LS.Active')
        try:
            if player:player.halt()
        finally:
            loader.stopped=True
            server.close()
            if update:update.join(1)
            event('service.exit')


if sys.platform.startswith('linux') and platform.machine() in ('aarch64','arm64'):
    run()
