"""Map Kodi playlist entries to slots on the current Spotify page."""
from urllib.parse import urlsplit, parse_qs
import xbmc
from lionlog import event

def following(playlist,urls,index,rows):
    if xbmc.getCondVisibility('Playlist.IsRepeatOne'):
        return index
    pos=playlist.getposition()
    size=playlist.size()
    if pos<0:
        pos=index
    if not size:
        return None
    if pos+1>=size and not xbmc.getCondVisibility('Playlist.IsRepeatAll'):
        return None
    return slot_at(playlist,urls,rows,(pos+1)%size)

def window_slots(playlist,urls,rows,index):
    pos,size=playlist.getposition(),playlist.size()
    if pos<0 or pos>=size:
        return [],[]
    depth=1 if xbmc.getCondVisibility('Playlist.IsRandom') else 4
    wrap=xbmc.getCondVisibility('Playlist.IsRepeatAll')
    def scan(step):
        result=[]
        for n in range(1,min(size,depth+1)):
            at=pos+step*n
            if not wrap and not 0<=at<size:
                break
            slot=slot_at(playlist,urls,rows,at%size)
            if slot<0 or slot==index:
                break
            result.append(slot)
        return result
    return scan(-1),scan(1)

def slot_at(playlist,urls,rows,at):
    try:
        path=playlist[at].getPath().split('|')[0]
        if path in urls:
            return urls.index(path)
        parsed=urlsplit(path)
        if parsed.scheme=='plugin' and parsed.netloc=='plugin.audio.lionstream':
            fields=parse_qs(parsed.query)
            if fields.get('view')==['start']:
                tid=fields.get('key',[''])[0]
                slot=int(fields.get('index',['-1'])[0])
                if 0<=slot<len(rows) and rows[slot][0]==tid:
                    return slot
                matches=[i for i,row in enumerate(rows) if row[0]==tid]
                if len(matches)==1:
                    return matches[0]
    except (RuntimeError,IndexError,AttributeError,ValueError,TypeError):
        pass
    return -1

def playback_index(stream,url,current,switching):
    ready,readers=stream.playback_snapshot()
    reported=stream.urls.index(url) if url in stream.urls else None
    # After EOF the HTTP handler can already be serving the handoff while
    # Kodi still reports the old URI. Never switch back to a closed reader.
    if ready is not None and (current is None or switching or ready!=current):
        return ready,'bridge'
    if reported in readers:
        return reported,'player'
    if ready is not None:
        return ready,'bridge'
    # A new reader waits for activation on non-buffered transitions.
    # Only use it once the previous reader is gone.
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
