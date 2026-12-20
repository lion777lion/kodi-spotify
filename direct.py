"""One Soloist process for the local player. Only the service mutates state."""
import queue
import random
import time
from lionlog import event
from shared import launch,stop,error,track_id
from session import Session
from metadata import best_image,merge_cover


def entity(item):
    d=item.get('decorations') or {}
    artists=[((c.get('entity') or c).get('decorations',{}).get('identity') or {}).get('name','')
             for c in d.get('creators') or []]
    covers=(d.get('visual_identity') or {}).get('cover') or []
    return ((d.get('identity') or {}).get('name',''),', '.join(filter(None,artists)),
            (d.get('playback') or {}).get('duration_ms',0),best_image(covers))


class Player:
    def __init__(self,room,notice):
        self.room=room
        self.notice=notice
        self.rows={}
        for i,row in enumerate(list(room.rows)):
            if not row[0] or track_id(row[0])!=row[0]:
                raise ValueError('track')
            key=room.ticket[:8]+'-'+str(i)
            self.rows[key]=('spotify:track:'+row[0],row[1],row[2],row[3] if len(row)>3 else {})
        self.loaded=len(self.rows)
        self.revision=0
        self.waiting=None
        self.order=list(self.rows)
        self.key=self.order[room.index]
        self.shuffle=False
        self.repeat='off'
        self.proc=self.link=None
        self.mode='idle'
        self.anchor=0
        self.stamp=time.monotonic()
        self.speed=0
        self.last_query=0
        self.active=self.auth=False
        self.actions=None
        self.pending=None
        self.deadline=self.idle_at=0
        self.neighbours={}
        self.rows_cache=None
        self.reconnecting=False

    def extend(self):
        new=[]
        for row in self.room.rows[self.loaded:]:
            key=self.room.ticket[:8]+'-'+str(self.loaded)
            self.rows[key]=('spotify:track:'+row[0],row[1],row[2],row[3])
            new.append(key)
            self.loaded+=1
        if new:
            if self.shuffle:
                start=self.order.index(self.key)+1
                tail=self.order[start:]+new
                random.shuffle(tail)
                self.order[start:]=tail
            else:
                self.order.extend(new)
            self.rows_cache=None
        if self.waiting is not None:
            auto=self.waiting
            self.waiting=None
            self.step(1,auto)

    def position(self):
        value=self.anchor
        if self.mode=='playing':
            value+=max(0,time.monotonic()-self.stamp)*1000*self.speed
        duration=self.rows[self.key][3].get('duration',0)
        return int(max(0,min(value,duration) if duration else value))

    def snapshot(self):
        if self.rows_cache is None:
            self.revision+=1
            self.rows_cache=tuple((key,self.rows[key][1],self.rows[key][3].get('duration',0)) for key in self.rows)
        _,title,artist,meta=self.rows[self.key]
        return dict(title=title,artist=artist,cover=meta.get('art',''),current=self.key,
                    duration_ms=meta.get('duration',0),position_ms=(self.position()//1000)*1000,
                    status=self.mode,shuffle=self.shuffle,repeat=self.repeat,queue=self.rows_cache,revision=self.revision)

    def start(self):
        self.mode='buffering'
        self.deadline=time.monotonic()+10
        self.proc=launch(daemon=True)
        self.link=Session(self.proc)
        event('direct.open')

    def halt(self):
        # No account-wide command on shutdown. Only end our own local output.
        link,proc=self.link,self.proc
        self.proc=self.link=None
        self.auth=self.active=self.reconnecting=False
        self.mode='idle'
        self.waiting=None
        self.pending=self.actions=None
        self.neighbours={}
        self.anchor=self.speed=self.idle_at=self.deadline=0
        try:
            if link:link.close()
        finally:
            if proc:stop(proc)
        event('direct.stopped')

    def allowed(self,name):
        return self.actions is None or name in self.actions

    def send(self,name,**args):
        self.link.command(name,**args)

    def modes(self):
        if self.allowed('set_repeat'):
            if self.repeat=='track':
                self.send('set_repeat_context',enabled=False)
                self.send('set_repeat_track',enabled=True)
            else:
                self.send('set_repeat_track',enabled=False)
                self.send('set_repeat_context',enabled=self.repeat=='context')

    def change_order(self,enabled):
        if enabled==self.shuffle:return
        self.shuffle=enabled
        self.order=list(self.rows)
        if enabled:
            self.order.remove(self.key)
            random.shuffle(self.order)
            self.order.insert(0,self.key)
        self.rows_cache=None

    def select(self,key,skip=None):
        if key not in self.rows:return
        self.waiting=None
        self.key=key
        self.anchor=self.speed=self.idle_at=0
        self.mode='buffering'
        if not self.link:
            self.start()
            return
        if not self.auth:return
        uri=self.rows[key][0]
        self.pending=uri
        self.deadline=time.monotonic()+12
        if skip and self.neighbours.get(skip)==uri and self.allowed(skip):
            self.send(skip)
        else:
            self.send('play',uri=uri)
        self.neighbours={}
        self.actions=None
        self.send('get_state')
        self.last_query=time.monotonic()
        event('direct.select',index=self.order.index(key))

    def step(self,delta,automatic=False):
        at=self.order.index(self.key)+delta
        if automatic and self.repeat=='track':
            return self.select(self.key)
        if at>=len(self.order) and self.room.source and (self.room.source.nxt or len(self.room.rows)>self.loaded):
            self.waiting=automatic
            self.idle_at=0
            return
        if not 0<=at<len(self.order):
            if self.repeat!='context':
                if automatic:self.halt()
                elif delta<0:self.select(self.key)
                return
            at%=len(self.order)
        self.select(self.order[at],None if automatic else ('skip_next' if delta>0 else 'skip_prev'))

    def command(self,cmd,key=None):
        event('direct.action',action=cmd)
        if cmd=='stop':self.halt();return
        if cmd=='play_item':
            if key in self.rows:self.select(key)
            return
        if cmd=='play_pause':
            if not self.link:self.start();return
            if not self.auth:return
            op='play' if self.mode=='paused' else 'pause'
            if self.allowed(op):
                self.send(op)
                self.send('get_state')
            return
        if cmd in ('previous','next'):
            self.step(1 if cmd=='next' else -1)
            return
        if cmd=='shuffle':
            self.change_order(not self.shuffle)
        elif cmd=='repeat':
            if self.auth and not self.allowed('set_repeat'):return
            self.repeat={'off':'context','context':'track','track':'off'}[self.repeat]
            if self.auth:self.modes()

    def changed(self,item):
        uri=item.get('uri')
        if not uri:return
        if self.pending:
            if uri!=self.pending:return
            self.pending=None
            self.deadline=0
            self.send('get_queue',limit=0)
        elif self.rows[self.key][0]!=uri:
            # At a natural boundary keep the selected Kodi page authoritative.
            duration=self.rows[self.key][3].get('duration',0)
            if duration and self.position()>=duration-1500 and self.mode=='playing':
                nxt=(self.order.index(self.key)+1)%len(self.order)
                if self.repeat=='track' or self.rows[self.order[nxt]][0]!=uri or (not nxt and self.repeat=='off'):
                    self.step(1,True)
                    return
            start=self.order.index(self.key)+1
            key=next((k for k in self.order[start:]+self.order[:start] if self.rows[k][0]==uri),None)
            if not key:
                key=self.room.ticket[:8]+'-remote-'+str(len(self.rows))
                self.rows[key]=(uri,'Spotify','',{})
                self.order.insert(start,key)
                self.rows_cache=None
            self.key=key
            self.anchor=self.idle_at=0
            self.stamp=time.monotonic()
            self.actions=None
            self.send('get_queue',limit=0)
        title,artist,duration,cover=entity(item)
        old=self.rows[self.key]
        meta=merge_cover(old[3],cover)
        if duration:
            meta={**meta,'duration':duration}
        updated=(uri,title or old[1],artist or old[2],meta)
        if updated!=old:
            self.rows[self.key]=updated
            if updated[1]!=old[1] or meta.get('duration')!=old[3].get('duration'):
                self.rows_cache=None

    def observe(self,msg):
        kind=msg.get('type')
        now=time.monotonic()
        if kind=='offline':
            if self.reconnecting or not self.auth or self.proc.poll() is not None:
                raise RuntimeError('Soloist disconnected. Check pairing.')
            self.link.close()
            self.link=Session(self.proc)
            self.reconnecting=True
            self.auth=False
            self.deadline=now+5
            return
        if kind=='auth_state':
            if not msg.get('logged_in'):
                if self.auth:raise RuntimeError('Soloist signed out. Check pairing.')
                return
            if not self.auth:
                self.auth=True
                if self.reconnecting:
                    self.reconnecting=False
                    self.deadline=now+5
                    self.send('get_state')
                    self.send('get_queue',limit=0)
                else:
                    self.send('activate')
                    self.select(self.key)
                    self.modes()
            elif self.active and msg.get('is_active') is False:
                self.halt()
            return
        if not self.auth:return
        if kind=='error':
            event('direct.rejected')
            self.notice('Soloist rejected a command. Check playback and pairing.')
            if now-self.last_query>2:
                self.send('get_state')
                self.last_query=now
            return
        if kind=='queue_changed':
            for field,cmd in [('previous','skip_prev'),('upcoming','skip_next')]:
                entries=msg.get(field) or []
                self.neighbours[cmd]=((entries[0].get('item') or {}).get('uri') if entries else None)
            return
        if msg.get('is_active') is True:
            self.active=True
        elif msg.get('is_active') is False and self.active:
            event('direct.transfer')
            self.halt()
            return
        item=msg.get('item') or {}
        if kind in ('track_changed','playback_state'):
            self.changed(item)
            if not self.link or (item.get('uri') and item['uri']!=self.rows[self.key][0]):return
        if self.pending:return
        if kind=='playback_state':
            self.actions=msg.get('available_actions')
            self.deadline=0
        if kind in ('playback_state','options_changed'):
            opts=msg.get('options') or {}
            if opts.get('repeat') in ('off','track','context'):self.repeat=opts['repeat']
        status=msg.get('status')
        if status in ('idle','playing','paused','buffering'):
            if status=='idle':
                if self.mode=='playing' and not self.idle_at:self.idle_at=now+.35
                return
            else:
                self.anchor=self.position()
                self.stamp=now
                self.mode=status
                self.speed=1 if status=='playing' else 0
                self.idle_at=0
        pos=msg.get('position')
        if isinstance(pos,dict) and 'position_ms' in pos:
            self.speed=0 if status in ('paused','idle') or (not status and self.mode=='paused') else pos.get('speed',self.speed)
            age=max(0,min(5000,time.time()*1000-(pos.get('timestamp_ms') or time.time()*1000)))
            self.anchor=pos['position_ms']+age*self.speed
            self.stamp=now
            if self.speed>0:
                self.idle_at=0
                self.mode='playing'

    def tick(self):
        self.extend()
        if self.proc and self.proc.poll() is not None:
            raise RuntimeError(error(self.proc.poll()))
        for _ in range(64):
            if not self.link:break
            try:msg=self.link.inbox.get_nowait()
            except queue.Empty:break
            self.observe(msg)
        for _ in range(20):
            try:cmd,key=self.room.commands.get_nowait()
            except queue.Empty:break
            self.command(cmd,key)
        now=time.monotonic()
        if self.pending and self.auth and now-self.last_query>1.5:
            self.send('get_state')
            self.last_query=now
        if self.deadline and now>self.deadline:
            raise RuntimeError('Soloist did not confirm playback. Check pairing.')
        if self.idle_at and now>=self.idle_at:
            self.step(1,True)
