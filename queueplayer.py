"""Kodi owns playlist order. Soloist owns the playback cache and one lookahead."""
import json
from urllib.parse import urlsplit, parse_qs
import time
import xbmc
from lionlog import Watch, event, elapsed
from shared import PROP, track_id, launch, stop, error, audio_item
from bridge import Bridge, Stream
from session import Session
from cable import device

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
    try:
        path=playlist[(pos+1)%size].getPath().split('|')[0]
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

def play_page(request, window, monitor, notify):
    start, rows, token = json.loads(request)
    if not 0 <= start < len(rows) <= 50 or not all(t and track_id(t)==t for t,*_ in rows):
        raise ValueError()
    event('queue.open',size=len(rows),start=start,request=token[:6])
    device()
    event('cable.detected')
    player = xbmc.Player()
    playlist = xbmc.PlayList(xbmc.PLAYLIST_MUSIC)
    stream=Bridge(Stream,len(rows))
    uris=['spotify:track:'+row[0] for row in rows]
    watch=Watch()
    proc=link=None
    current=None
    opened=time.monotonic()
    initialized=len(rows)==1
    deadline=opened+25
    report=check=0
    authenticated=started=matched=playing=switching=paused=False
    actual=queued=boundary=idle=None
    repeat=activated=False
    def abort(msg):
        event('queue.abort',index=current)
        if not window.getProperty(PROP) and (current is not None or stream.ready):
            xbmc.executebuiltin('PlayerControl(Stop)',False)
        notify(msg)
    try:
        reply=PROP+'.response.'+token
        stream.activate(stream.paths[start])
        window.setProperty(PROP+'.routes',json.dumps([[r[0] for r in rows],stream.urls]))
        window.setProperty(reply+'.sent','1')
        window.setProperty(reply,stream.urls[start])
        event('queue.resolved',index=start)
        while not monitor.waitForAbort(.05):
            now=time.monotonic()
            watch.mark('service.poll')
            window.setProperty(PROP+'.alive',str(time.time()))
            if window.getProperty(PROP):
                event('queue.interrupted')
                break
            stopped=monitor.stopped_at
            if stopped>=opened and now-stopped>=.6 and not any(
                    p!=stream.active for p in tuple(stream.readers)):
                event('queue.stop_received',index=current)
                break
            if stream.failure:
                abort('VB-CABLE error: '+stream.failure)
                break
            if now>=report:
                report=now+5
                event('queue.pulse',index=current,blocks=stream.sequence,clients=len(stream.clients),
                      signal=stream.signal,paused=paused,playing=playing,queued=queued,switching=switching)
            if proc is None and stream.ready and stream.active in stream.readers:
                watch.mark('source.launch')
                proc=launch(daemon=True)
                link=Session(proc,stream)
            if proc and proc.poll() is not None:
                abort(error(proc.returncode))
                break
            watch.mark('player.getPlayingFile')
            try:
                url=player.getPlayingFile().split('|')[0] if player.isPlaying() else ''
            except RuntimeError:
                url=''
            index,origin=playback_index(stream,url,current,switching)
            if index is None or (switching and index==current):
                if switching and now>deadline:
                    event('queue.eof_timeout',index=current)
                    break
                if current is not None and not switching and now-last_seen>1.5:
                    event('player.left',other=bool(url))
                    break
                if current is None and now>deadline:
                    event('queue.inactive')
                    break
                continue
            last_seen=now
            if not initialized:
                initialized=True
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
            if index!=current:
                adopt=switching and actual==uris[index] and boundary is not None
                event('player.transition',previous=current,index=index,buffered=adopt,origin=origin)
                opened=now
                if current is not None and not switching and started and not paused:
                    link.command('pause')
                stream.activate(stream.paths[index],boundary if adopt else None)
                current=index
                started=matched=playing=adopt
                switching=paused=False
                idle=queued=boundary=None
                deadline=now+25
                check=0
                if not adopt:
                    actual=None
                else:
                    link.command('get_state')
            if now>deadline and (not matched or not stream.signal) and not paused:
                abort('Playback timed out. Check Soloist, pairing and CABLE Output.')
                break
            if not link:
                continue
            watch.mark('soloist.events')
            for _ in range(64):
                if link.inbox.empty():
                    break
                msg,marker=link.inbox.get_nowait()
                kind=msg.get('type')
                if kind=='offline':
                    abort('Lost the local Soloist connection.')
                    return
                if kind=='auth_state':
                    authenticated=bool(msg.get('logged_in'))
                    event('soloist.auth',ready=authenticated)
                elif kind in ('command_result','error'):
                    event('soloist.reply',kind=kind,cmd=msg.get('command'))
                if kind=='queue_changed' and started:
                    upcoming=msg.get('upcoming') or []
                    if upcoming and queued is not None:
                        first=(upcoming[0].get('item') or {}).get('uri')
                        event('queue.confirm',expected=first==uris[queued])
                if not started:
                    continue
                if kind in ('track_changed','playback_state'):
                    uri=(msg.get('item') or {}).get('uri')
                    if uri:
                        actual=uri
                        if uri==uris[index]:
                            matched=True
                            idle=None
                        elif matched and playing and not paused:
                            boundary=marker
                            stream.boundary=marker
                            event('source.changed',expected=queued is not None and uri==uris[queued])
                if kind in ('playback_changed','playback_state'):
                    status=msg.get('status')
                    event('source.state',status=status)
                    if status=='playing' and (not actual or matched):
                        playing=True
                        idle=None
                    elif status=='idle' and matched and playing and not paused:
                        idle=now
            if not authenticated:
                continue
            if not started:
                if stream.ready!=stream.active:
                    continue
                if not activated:
                    link.command('activate')
                    activated=True
                link.command('play',uri=uris[index])
                link.command('get_state')
                started=True
                if repeat:
                    link.command('set_repeat_track',enabled=False)
                    repeat=False
                event('source.start',index=index,elapsed_ms=elapsed(opened))
                continue
            if not matched:
                continue
            watch.mark('player.pause')
            state=xbmc.getCondVisibility('Player.Paused')
            if state!=paused:
                paused=stream.paused=state
                link.command('pause' if state else 'play')
                deadline=now+25
                event('player.pause',enabled=state)
            if paused:
                continue
            if matched and not playing and now>deadline:
                abort('Soloist did not start playback.')
                break
            if now<check and boundary is None and idle is None:
                continue
            check=now+.75
            watch.mark('playlist.next')
            nxt=following(playlist,stream.urls,index,rows)
            one=nxt==index
            if boundary is not None or (idle is not None and now-idle>.25):
                if not stream.signal:
                    abort('Soloist switched tracks without audio. Check CABLE Output.')
                    break
                if one:
                    link.command('play',uri=uris[index])
                    boundary=stream.boundary=idle=queued=None
                    matched=playing=False
                    deadline=now+25
                    event('queue.repeat',index=index)
                else:
                    # Complete the HTTP body. Kodi may immediately re-enter main.py.
                    # Never synchronously ask Kodi to resolve its own next item.
                    event('queue.eof',index=index,next=nxt)
                    switching=True
                    deadline=now+(10 if nxt is not None else 1)
                    if nxt is not None and nxt>=0 and actual==uris[nxt] and boundary is not None:
                        stream.finish(stream.paths[nxt],boundary)
                    else:
                        if actual!=uris[index]:
                            link.command('pause')
                        boundary=None
                        stream.finish()
                continue
            if not playing or not stream.signal:
                continue
            if repeat!=one:
                link.command('set_repeat_track',enabled=one)
                repeat=one
            # A change in Kodi's order takes precedence on transition.
            # Soloist has no remove-from-queue command. Do not append a
            # second prediction when the first becomes stale.
            if queued is None and nxt is not None and nxt>=0 and not one and uris[nxt]!=uris[index]:
                queued=nxt
                link.command('add_to_queue',uri=uris[nxt])
                link.command('get_queue',limit=1)
                event('queue.lookahead',index=index,next=nxt)
    finally:
        window.clearProperty(PROP+'.routes')
        event('queue.closing',index=current)
        try:
            watch.mark('bridge.close')
            stream.close()
        finally:
            try:
                if link:
                    link.close()
                stop(proc)
            finally:
                watch.close()
                event('queue.closed')
