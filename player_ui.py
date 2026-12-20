"""Dedicated Kodi UI interpreter for the Lion Material player."""
import os
import sys
import queue
import threading
import time
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
import xbmc
import xbmcgui
import xbmcaddon
from local_control import call,Unavailable
from lion_stream_window import open_player
from lionlog import event,failed


class Bridge:
    def __init__(self,ticket):
        self.ticket=ticket
        self.selected=None
        self.state={'queue':()}
        self.commands=queue.Queue()
        self.lock=threading.RLock()
        self.callback=None
        self.done=threading.Event()
        self.worker=threading.Thread(target=self.run,daemon=True)
        self.error=None

    def snapshot(self):
        return self.state

    def receive(self,action):
        snap=call(action,ticket=self.ticket,revision=self.state.get('revision'))
        if snap is None:
            raise Unavailable('The playback session ended.')
        if not snap:return None
        if 'queue' not in snap:
            snap['queue']=self.state['queue']
            return snap
        batch=snap['queue']
        count=snap.pop('count')
        while len(batch)<count:
            more=call('slice',ticket=self.ticket,revision=snap['revision'],start=len(batch))
            if not more:return None
            batch.extend(more)
        if not batch:
            event('window.empty_source',revision=snap['revision'])
            return None
        snap['queue']=tuple(map(tuple,batch))
        event('window.source',count=count,revision=snap['revision'])
        return snap

    def subscribe(self,callback):
        self.callback=callback
        self.worker.start()
        return self.unsubscribe

    def unsubscribe(self):
        with self.lock:
            self.callback=None
        self.done.set()

    def dispatch(self,action,*args):
        self.commands.put((action,args[0] if args else None))

    def run(self):
        try:
            if not call('attach',ticket=self.ticket):
                raise Unavailable('Player session expired.')
            while not self.done.is_set() or not self.commands.empty():
                try:
                    cmd,key=self.commands.get(timeout=.15)
                except queue.Empty:
                    pass
                else:
                    if not call('command',ticket=self.ticket,cmd=cmd,key=key):
                        raise Unavailable('The playback session ended.')
                if self.done.is_set():continue
                snap=self.receive('poll')
                if not snap:continue
                rows=snap['queue']
                with self.lock:
                    if not self.callback:continue
                    snap['queue']=self.state['queue'] if rows==self.state['queue'] else rows
                    if snap!=self.state:
                        self.state=snap
                        self.callback(snap)
        except Exception as exc:
            if self.done.is_set():return
            failed('window.update_failed',exc)
            self.error='Player connection lost. Reopen Lion Stream.'
            callback=self.callback
            if callback and not self.done.is_set():
                callback.__self__.close()

def run(ticket):
    bridge=Bridge(ticket)
    try:
        path=xbmcaddon.Addon('plugin.audio.lionstream').getAddonInfo('path')
        # A background page can land between the first and last queue slice.
        for _ in range(3):
            initial=bridge.receive('prepare')
            if initial:break
        if not initial:raise Unavailable('No tracks in the source list.')
        bridge.state=initial
        open_player(bridge,path)
    finally:
        bridge.done.set()
        # Deliver clicks queued immediately before Back, including Stop.
        if bridge.worker.is_alive():
            bridge.worker.join(1.7)
        call('leave',ticket=ticket,selected=bridge.selected)
    if bridge.error:
        xbmcgui.Dialog().notification('Lion Stream',bridge.error,time=4000)


if __name__=='__main__':
    try:
        run(sys.argv[1])
    except Exception as exc:
        failed('window.failed',exc)
        xbmcgui.Dialog().notification('Lion Stream','Unable to open the player. Check the skin and service.',time=4500)
