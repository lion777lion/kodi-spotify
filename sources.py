"""Append-only Spotify sources shared by native directories and the player."""
import secrets
import threading
import time
import xbmc
from catalog import fetch
from lionlog import failed
from spotify_api import Problem


class Source:
    def __init__(self,kind,params,entries,nxt):
        self.slot=secrets.token_hex(8)
        self.kind=kind
        self.params=params
        self.entries=[]
        self.rows=[]
        self.seen=set()
        self.shown=len(entries)
        self.refresh_until=0
        self.append(entries,nxt)

    def append(self,entries,nxt):
        self.entries.extend(entries)
        self.rows.extend(row[1:] for row in entries if row[0]=='track')
        marker=tuple(sorted(nxt.items()))
        self.nxt=nxt if marker not in self.seen else {}
        self.seen.add(marker)


class Loader:
    def __init__(self,control,notice):
        self.control=control
        self.notice=notice
        self.thread=None
        self.check_at=0
        self.stopped=False

    def tick(self):
        now=time.monotonic()
        if now<self.check_at:return
        self.check_at=now+.25
        c=self.control
        room=c.room
        playing=room.source if room and not room.closed else None
        visible=None
        if c.sources and not (room and room.attached):
            slot=xbmc.getInfoLabel('Container.Property(LionStream.Source)')
            visible=c.sources.get(slot)
            if visible and visible.refresh_until<=now:
                pos=xbmc.getInfoLabel('Container.CurrentItem')
                near=not visible.shown or (pos.isdigit() and int(pos)>=visible.shown-min(12,visible.shown//3))
                if len(visible.entries)>visible.shown and (near or not visible.nxt):
                    if xbmc.getInfoLabel('Container.Property(LionStream.Source)')==slot:
                        visible.refresh_until=now+5
                        xbmc.executebuiltin('Container.Refresh')
        if self.thread and self.thread.is_alive():return
        # A visible directory can prefetch one page while playback keeps loading.
        src=playing
        if (visible and visible.nxt and len(visible.entries)<=visible.shown
                and visible.refresh_until<=now):
            src=visible
        if not src or not src.nxt:return
        self.thread=threading.Thread(target=self.load,args=(src,),daemon=True)
        self.thread.start()

    def load(self,src):
        try:
            rows,nxt=fetch(src.kind,**dict(src.params,**src.nxt))
            with self.control.lock:
                if not self.stopped:
                    src.append(rows,nxt)
        except Exception as exc:
            failed('source.load_failed',exc)
            src.nxt={}
            if not self.stopped:
                self.notice(str(exc) if isinstance(exc,Problem) else 'Unable to load more items. Refresh to retry.')
