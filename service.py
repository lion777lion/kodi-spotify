import json
import sys
import time
import xbmc
import xbmcgui as gui
from shared import PROP
from queueplayer import play_page

def notify(text):
    gui.Dialog().notification('Lion Stream',text,time=6000)

if sys.platform=='win32':
    win=gui.Window(10000)
    mon=xbmc.Monitor()
    win.clearProperty(PROP)
    win.clearProperty(PROP+'.busy')
    try:
        while not mon.waitForAbort(.15):
            win.setProperty(PROP+'.alive',str(time.time()))
            request=win.getProperty(PROP)
            if not request:
                continue
            win.clearProperty(PROP)
            if not request.startswith('['):
                continue
            win.setProperty(PROP+'.busy','1')
            reply=''
            try:
                reply=PROP+'.response.'+json.loads(request)[2]
                play_page(request,win,mon,notify)
            except Exception as exc:
                msg='CABLE Output was not found.' if isinstance(exc,LookupError) else 'Playback failed (%s).'%type(exc).__name__
                if reply and not win.getProperty(reply+'.sent'):
                    win.setProperty(reply,msg)
                else:
                    notify(msg)
            finally:
                if reply:
                    win.clearProperty(reply+'.sent')
                win.clearProperty(PROP+'.busy')
    finally:
        win.clearProperty(PROP+'.alive')
