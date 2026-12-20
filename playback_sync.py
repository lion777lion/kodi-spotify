"""Synchronize control requests without blocking Kodi or the capture thread."""
from lionlog import event


class Resume:
    def __init__(self, stream, link):
        self.stream = stream
        self.link = link
        self.pending = False

    def change(self, paused, index, now):
        self.pending = not paused
        self.stream.hold(index if self.pending else None)
        self.start = now
        self.query = now + .35
        self.sent = False
        self.link.command('pause' if paused else 'play')
        event('player.pause', enabled=paused, block=self.stream.sequence)

    def observe(self, msg, marker, now):
        if not self.pending:
            return
        kind = msg.get('type')
        if kind == 'resume_sent':
            self.sent = True
            self.floor = marker
            self.timestamp = msg['timestamp_ms']
            return
        if not self.sent or marker < self.floor:
            return
        pos = msg.get('position') or {}
        if not isinstance(pos, dict):
            pos = {}
        stamp = pos.get('timestamp_ms')
        if isinstance(stamp, (int, float)) and stamp < self.timestamp - 100:
            return
        if kind == 'position_sync':
            if pos.get('speed') != 1:
                return
        elif kind not in ('playback_changed', 'playback_state') or msg.get('status') != 'playing':
            return
        self.release(kind, marker, now)

    def release(self, reason, marker, now):
        self.pending = False
        if self.sent:
            # Exclude audio captured while paused. Keep up to 500 ms from
            # after the actual play command if the acknowledgement was late.
            marker=max(self.floor,marker-10)
        self.stream.release(marker, resumed=self.sent)
        event('resume.release', reason=reason, block=marker, wait_ms=int((now-self.start)*1000))

    def tick(self, now):
        if self.pending and now >= self.query:
            self.link.command('get_state')
            self.query = now + .65
        if self.pending and now-self.start >= 2:
            # Older builds may omit transport events. Never leave HTTP suspended.
            self.release('timeout', self.stream.sequence, now)



def repeat_mode(link, one):
    # The order matters for Soloist: disable the other mode first.
    if one:
        link.command('set_repeat_context',enabled=False)
        link.command('set_repeat_track',enabled=True)
    else:
        link.command('set_repeat_track',enabled=False)
        link.command('set_repeat_context',enabled=False)


class SourceState:
    """Open the PCM gate only for the requested item after play was dispatched."""
    def __init__(self, uri):
        self.uri=uri
        self.dispatched=False
        self.matched=False
        self.playing=False
        self.idle=None
        self.ended=False
        self.position=0

    def observe(self, msg, marker, now, stream, paused, resume):
        kind=msg.get('type')
        if kind=='start_sent':
            if msg.get('uri')==self.uri:
                self.dispatched=True
            return
        if not self.dispatched or self.ended:
            return
        item=msg.get('item') or {}
        uri=item.get('uri')
        if kind in ('track_changed','playback_state') and uri:
            if uri!=self.uri:
                if self.matched and self.playing and not paused:
                    self.ended=True
                    event('source.changed')
                return
            if not self.matched:
                self.playing=False
            self.matched=True
        if not self.matched:
            return
        if kind in ('playback_changed','playback_state'):
            status=msg.get('status')
            event('source.state',status=status)
            if status=='playing':
                self.playing=True
                self.idle=None
            elif status=='idle' and self.playing and not paused and self.idle is None:
                self.idle=now
        if kind=='position_sync':
            pos=msg.get('position') or {}
            self.position=pos.get('position_ms',0)
            event('source.sync',speed=pos.get('speed'),position_ms=self.position,block=marker)
            if pos.get('speed')==1:
                self.playing=True
                self.idle=None
        if not paused and not resume.pending and self.playing and stream.paused:
            stream.release(marker)
            event('source.gate_open',block=marker)
        if not uri or uri==self.uri:
            resume.observe(msg,marker,now)

    def complete(self,now):
        return self.ended or (self.idle is not None and now-self.idle>.25)
