"""Only actual HTTP readers select audio. Page order is a prefetch hint."""
import xbmc
from lionlog import event


def initial_modes():
    repeat='off'
    if xbmc.getCondVisibility('Playlist.IsRepeatOne'):
        repeat='one'
    elif xbmc.getCondVisibility('Playlist.IsRepeatAll'):
        repeat='all'
    return {'repeat':repeat,'shuffled':xbmc.getCondVisibility('Playlist.IsRandom')}


class ManualSwitch:
    """Track resolution separately from automatic Soloist handoff."""
    def __init__(self):
        self.handled = self.target = self.closed_at = None
        self.pending = False

    @property
    def waiting(self):
        return self.closed_at is not None

    def expired(self, now):
        # Abandon an orphaned session without re-entering Kodi.
        return self.waiting and now - self.closed_at >= 30

    def observe(self, selection, stream, current, switching, prefetch, now):
        target, ticket, confirmed = selection
        self.pending = ticket is not None and ticket != self.handled and target != current
        self.target = target if self.pending else None
        index, origin = playback_index(stream, self.target, current, switching)
        if index is not None and index == target:
            self.handled = ticket
            self.pending = False
        if (self.pending and confirmed and not prefetch and not switching
                and not self.waiting and current is not None and index in (None, current)):
            # An acknowledged URL may be waiting for EOF before its first GET.
            # An unconfirmed resolver or Kodi prefetch cannot end the old track.
            event('queue.manual_eof', previous=current, index=target)
            stream.finish()
            self.closed_at = now
            return None, 'draining'
        return index, origin

    def connected(self, index, now):
        if self.waiting:
            event('queue.reader_ready', index=index, wait_ms=round((now-self.closed_at)*1000))
            self.closed_at = None


def window_slots(size,index,wrap):
    def scan(step):
        result=[]
        for n in range(1,min(size,5)):
            at=index+step*n
            if not wrap and not 0<=at<size:
                break
            result.append(at%size)
        return result
    return scan(-1),scan(1)


def playback_index(stream,selected,current,switching):
    ready,readers=stream.playback_snapshot()
    if ready is not None and (current is None or switching or ready!=current):
        return ready,'bridge'
    if selected in readers and selected!=current:
        return selected,'resolved_reader'
    if ready is not None:
        return ready,'bridge'
    if current is not None and len(readers)==1 and current not in readers:
        return readers[0],'reader'
    return None,'waiting'


def extend_playlist(playlist,stream,index,rows,watch,audio_item):
    watch.mark('playlist.inspect')
    size=playlist.size()
    pos=playlist.getposition()
    event('playlist.inspect',size=size,position=pos,selected=index)
    # Kodi already opened the resolved URL. Never replay it here.
    # Preserve Kodi-managed queues and extend only this single item.
    if size==1 and pos==0:
        watch.mark('playlist.extend')
        for j in range(index+1,len(rows)):
            playlist.add(stream.urls[j],audio_item(stream.urls[j],rows[j]))
        for j in reversed(range(index)):
            playlist.add(stream.urls[j],audio_item(stream.urls[j],rows[j]),0)
        event('playlist.extended',size=playlist.size(),position=playlist.getposition())
    elif size==0:
        watch.mark('playlist.populate')
        for path,row in zip(stream.urls,rows):
            playlist.add(path,audio_item(path,row))
        event('playlist.populated',size=playlist.size(),position=playlist.getposition())
    else:
        event('playlist.preserved',size=size,position=pos)
        return size==len(rows) and pos==index
    return True
