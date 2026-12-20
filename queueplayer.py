"""Kodi owns playlist order. Soloist owns the playback cache and transport."""
import json
import time
import xbmc
from lionlog import Watch, event, elapsed
from shared import playback_failure, PROP, track_id, launch, stop, error, audio_item
from bridge import Bridge, Stream
from session import Session
from cable import device
from playback_sync import Resume, Lookahead

from play_order import slot_at, following, window_slots, playback_index, extend_playlist

def prepare_source(proc,stream,link,opened,watch,monitor,window,reply,abort):
    """Wait for auth and a live capture before exposing any playback URL."""
    authenticated=False
    until=opened+7.5
    heartbeat=0
    while not monitor.waitForAbort(.05):
        now=time.monotonic()
        watch.mark('source.prepare')
        code=proc.poll()
        if code is not None:
            event('source.exit',code=code,elapsed_ms=elapsed(opened))
            abort(error(code))
            return
        if stream.failure:
            abort('VB-CABLE error: '+stream.failure)
            return
        if now>=heartbeat:
            window.setProperty(PROP+'.alive',str(time.time()))
            heartbeat=now+1
        if window.getProperty(PROP):
            window.setProperty(reply,'cancelled')
            return
        for _ in range(32):
            if link.inbox.empty():
                break
            msg,_marker=link.inbox.get_nowait()
            if msg.get('type')=='offline':
                code=proc.poll()
                abort(error(code) if code is not None else 'Soloist connection failed. Check the Lion Stream log.')
                return
            if msg.get('type')=='auth_state':
                authenticated=bool(msg.get('logged_in'))
                event('soloist.auth',ready=authenticated)
            if authenticated:
                break
        if authenticated and stream.sequence and proc.poll() is None:
            break
        if now>=until:
            event('source.prepare_timeout',auth=authenticated,captured=bool(stream.sequence))
            abort('Soloist is not signed in. Check pairing.' if not authenticated else 'No audio capture from CABLE Output.')
            return
    else:
        return
    return True

def play_page(request, window, monitor, notify=None):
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
    report=check=0
    started=matched=playing=switching=paused=False
    actual=queued=boundary=idle=None
    repeat=activated=False
    reply=PROP+'.response.'+token
    published=False
    def abort(msg):
        event('queue.abort',index=current,published=published)
        if not published:
            window.setProperty(reply,msg)
            return
        if not window.getProperty(PROP):
            playback_failure(window,msg)
        stream.finish()
    try:
        # Keep the resolver pending until both the source and capture are ready.
        # No Kodi URL, player command or playlist change on failed startup.
        watch.mark('source.launch')
        proc=launch(daemon=True)
        link=Session(proc,stream)
        look=Lookahead(link)
        resume=Resume(stream,link)
        back=ahead=[]
        skip=None
        if not prepare_source(proc,stream,link,opened,watch,monitor,window,reply,abort):
            return
        authenticated=True
        event('source.ready',elapsed_ms=elapsed(opened))
        opened=time.monotonic()
        deadline=opened+25
        heartbeat=poll_at=0
        startup=True
        last_av=monitor.av_started
        stream.activate(stream.paths[start])
        window.setProperty(PROP+'.routes',json.dumps([[r[0] for r in rows],stream.urls]))
        window.setProperty(reply+'.sent','1')
        published=True
        window.setProperty(reply,stream.urls[start])
        event('queue.resolved',index=start)
        while not monitor.waitForAbort(.05):
            now=time.monotonic()
            watch.mark('service.poll')
            # Do not touch the GUI window during PAPlayer initialisation.
            if startup and monitor.av_started>=opened:
                startup=False
                event('player.av_ready',elapsed_ms=elapsed(opened))
            if startup and now-opened>=8:
                event('player.av_pending',elapsed_ms=elapsed(opened))
                startup=False
            if not startup and now>=poll_at:
                poll_at=now+.2
                if now>=heartbeat:
                    watch.mark('window.heartbeat')
                    window.setProperty(PROP+'.alive',str(time.time()))
                    heartbeat=now+1
                watch.mark('window.request')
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
            code=proc.poll()
            if code is not None:
                event('source.exit',code=code,elapsed_ms=elapsed(opened))
                abort(error(code))
                break
            url=''
            if not startup and len(stream.readers)>1:
                watch.mark('player.getPlayingFile')
                try:
                    url=player.getPlayingFile().split('|')[0] if player.isPlaying() else ''
                except RuntimeError:
                    pass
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
            if not initialized and not startup:
                initialized=True
                extend_playlist(playlist,stream,index,rows,watch,audio_item)
            if monitor.av_started>last_av:
                last_av=monitor.av_started
                stream.av_start(index,last_av)
            if index!=current:
                adopt=switching and actual==uris[index] and boundary is not None
                event('player.transition',previous=current,index=index,buffered=adopt,origin=origin)
                if current is not None:
                    opened=now
                skip=None
                resume.pending=False
                if current is not None and not switching and started and not paused:
                    if matched and actual==uris[current] and uris[current]!=uris[index] and not repeat:
                        skip=look.skip(uris[index],back[:1]==[index],ahead[:1]==[index])
                    if not skip:
                        link.command('pause')
                look.reset()
                back=ahead=[]
                stream.activate(stream.paths[index],boundary if adopt else None)
                if skip:
                    stream.hold()
                    skip_until=now+1.2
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
            if skip and now>=skip_until:
                event('queue.skip_fallback',index=index,cmd=skip)
                skip=None
                started=matched=playing=False
                link.command('pause')
                # Keep the old track muted until the explicit URI is confirmed.
                actual=None
            watch.mark('soloist.events')
            for _ in range(64):
                if link.inbox.empty():
                    break
                msg,marker=link.inbox.get_nowait()
                kind=msg.get('type')
                if kind=='offline':
                    code=proc.poll()
                    abort(error(code) if code is not None else 'Lost the local Soloist connection.')
                    return
                if kind=='auth_state':
                    authenticated=bool(msg.get('logged_in'))
                    event('soloist.auth',ready=authenticated)
                elif kind in ('command_result','error'):
                    event('soloist.reply',kind=kind,cmd=msg.get('command'))
                if kind=='queue_changed' and matched:
                    check=0
                    look.observe(msg)
                if kind=='position_sync':
                    pos=msg.get('position') or {}
                    if isinstance(pos,dict):
                        event('source.sync',speed=pos.get('speed'),position_ms=pos.get('position_ms'),block=marker)
                if matched and (msg.get('item') or {}).get('uri',uris[index])==uris[index]:
                    resume.observe(msg,marker,now)
                if kind in ('playback_state','volume_changed') and isinstance(msg.get('volume'),(float,int)):
                    event('source.volume',percent=msg['volume'])
                if not started:
                    continue
                if kind in ('track_changed','playback_state'):
                    uri=(msg.get('item') or {}).get('uri')
                    if uri:
                        actual=uri
                        if uri==uris[index]:
                            if skip:
                                event('queue.skip_confirmed',index=index,cmd=skip)
                                stream.release(marker)
                                skip=None
                                if kind=='track_changed':
                                    link.command('get_state')
                            elif stream.paused and not paused and not resume.pending:
                                stream.release(marker)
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
                    link.command('set_volume',volume=100)
                    activated=True
                if skip:
                    link.command(skip)
                else:
                    link.command('play',uri=uris[index])
                link.command('get_state')
                started=True
                if repeat:
                    link.command('set_repeat_track',enabled=False)
                    repeat=False
                event('source.start',index=index,elapsed_ms=elapsed(opened))
                continue
            if not matched or startup:
                continue
            watch.mark('player.pause')
            state=xbmc.getCondVisibility('Player.Paused')
            if state!=paused:
                paused=state
                resume.change(state,index,now)
                deadline=now+25
                idle=None
            resume.tick(now)
            if paused or resume.pending:
                continue
            if not playing and now>deadline:
                abort('Soloist did not start playback.')
                break
            if now<check and boundary is None and idle is None:
                continue
            check=now+.75
            watch.mark('playlist.next')
            # Kodi can move its cursor ahead of the actual HTTP handoff.
            # Retain the last confirmed neighbors until that handoff.
            pos=playlist.getposition()
            if (boundary is None and idle is None and 0<=pos<playlist.size()
                    and slot_at(playlist,stream.urls,rows,pos) not in (-1,index)):
                continue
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
                check=now+.1
                continue
            if repeat!=one:
                link.command('set_repeat_track',enabled=one)
                repeat=one
            if not one:
                back,ahead=window_slots(playlist,stream.urls,rows,index)
                if ahead[:1]!=[nxt]:
                    ahead=[nxt] if nxt is not None and nxt>=0 else []
                if ahead and uris[ahead[0]]==uris[index]:
                    ahead=[]
                look.plan(back,ahead,uris,now)
                queued=look.queued
                if not look.reported and now<look.wait_until:
                    check=look.wait_until
    finally:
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
                if published:
                    window.clearProperty(PROP+'.routes')
                event('queue.closed')
