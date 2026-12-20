"""Own the local Soloist session independently of the modal skin window."""
import sys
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
    start_session()
    monitor=xbmc.Monitor()
    server=Server()
    server.start()
    event('service.start',python=sys.version_info.minor)
    control=server.control
    loader=Loader(control,notice)
    player=None
    try:
        while not monitor.waitForAbort(.05):
            loader.tick()
            with control.lock:
                r=control.room
                if not r:continue
                expired=time.monotonic()-r.seen>8
                closing=expired or r.closed
            if closing:
                if player:
                    player.halt()
                    player=None
                with control.lock:
                    if control.room is r:control.room=None
                if expired:notice('Player window unavailable. Check Lion Material.')
                continue
            if not r.claimed:continue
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
            if player:r.snapshot=player.snapshot()
    finally:
        try:
            if player:player.halt()
        finally:
            loader.stopped=True
            server.close()
            event('service.exit')


if sys.platform=='win32':
    run()
