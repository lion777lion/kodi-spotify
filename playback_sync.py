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
        self.stream.release(marker)
        event('resume.release', reason=reason, block=marker, wait_ms=int((now-self.start)*1000))

    def tick(self, now):
        if self.pending and now >= self.query:
            self.link.command('get_state')
            self.query = now + .65
        if self.pending and now-self.start >= 2:
            # Older builds may omit transport events. Never leave HTTP suspended.
            self.release('timeout', self.stream.sequence, now)


def neighbors(items):
    return [(entry.get('item') or {}).get('uri') for entry in items[:4]]


class Lookahead:
    """Only append to a verified prefix. Kodi always decides which URI wins."""
    def __init__(self, link):
        self.link = link
        self.reset()

    def reset(self):
        self.previous, self.upcoming = [], []
        self.target, self.appended = [], []
        self.reported = False
        self.confirmed = False
        self.wait_until = None
        self.queued = None

    def observe(self, msg):
        self.previous = neighbors(msg.get('previous') or [])
        self.upcoming = neighbors(msg.get('upcoming') or [])
        self.reported = True
        self.confirmed = bool(self.target and self.upcoming and self.upcoming[0]==self.target[0])
        event('queue.confirm', expected=self.confirmed, previous=len(self.previous),
              upcoming=len(self.upcoming))

    def skip(self, uri, previous, following):
        if previous and self.previous[:1] == [uri]:
            return 'skip_prev'
        if following and self.confirmed and self.upcoming[:1] == [uri]:
            return 'skip_next'

    def plan(self, back, ahead, uris, now):
        target = [uris[i] for i in ahead]
        if self.wait_until is None:
            self.wait_until = now + .15
            self.link.command('get_queue', limit=4)
        if self.target != target:
            self.target = target
            event('queue.window', previous=len(back), upcoming=len(ahead),
                  history_matches=sum(a==uris[b] for a,b in zip(self.previous,back)))
        self.confirmed = bool(target and self.upcoming[:1] == target[:1])
        if not target:
            self.queued = None
            return
        if not self.reported and now < self.wait_until:
            return
        if self.confirmed:
            self.queued = ahead[0]
        if self.upcoming != target[:len(self.upcoming)] or len(self.upcoming)>=len(target):
            return
        uri = target[len(self.upcoming)]
        if uri in self.appended or (self.appended and self.appended[-1] not in self.upcoming):
            return
        self.appended = self.appended + [uri]
        if not self.upcoming:
            self.queued = ahead[0]
        self.link.command('add_to_queue', uri=uri)
        self.link.command('get_queue', limit=4)
        event('queue.lookahead', next=ahead[len(self.upcoming)], depth=len(self.upcoming)+1)
