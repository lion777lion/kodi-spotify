"""Kodi owns playlist order. Soloist owns the playback cache and transport."""
import time
import xbmc
from lionlog import Watch, event, elapsed
from shared import Soloist, playback_failure, track_id, launch, stop, error, audio_item
from bridge import Bridge, Stream
from session import Session
from cable import device
from playback_sync import Resume, SourceState, repeat_mode
from recovery import Recovery
from options import flag

from play_order import ManualSwitch, extend_playlist, initial_modes

def prepare_source(proc,stream,link,opened,watch,monitor,request,abort):
    """Wait for auth and a live capture before exposing any playback URL."""
    authenticated=False
    until=opened+7.5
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
        if request.cancel.is_set():
            return
        for _ in range(32):
            if link.inbox.empty():
                break
            msg,_marker=link.inbox.get_nowait()
            if msg.get('type') in ('offline','error'):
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

def play_page(request, monitor):
    start, rows, token = request.index, request.rows, request.token
    if not 0 <= start < len(rows) <= 50 or not all(t and track_id(t)==t for t,*_ in rows):
        raise ValueError()
    event('queue.open',size=len(rows),start=start,request=token[:6])
    device()
    event('cable.detected')
    playlist = xbmc.PlayList(xbmc.PLAYLIST_MUSIC)
    stream=Bridge(Stream,len(rows))
    uris=['spotify:track:'+row[0] for row in rows]
    watch=Watch()
    owner=Soloist(launch,stop)
    link=None
    current=None
    opened=last_seen=time.monotonic()
    manual=ManualSwitch()
    modes=source=None
    report=0
    switching=paused=repeat=activated=published=False
    def abort(msg):
        event('queue.abort',index=current,published=published)
        if not published:
            request.reject(msg)
            return
        stream.finish()
        if not request.cancel.is_set():
            playback_failure(msg)
    try:
        # Keep the resolver pending until both the source and capture are ready.
        # No Kodi URL, player command or playlist change on failed startup.
        watch.mark('source.launch')
        proc=owner.open(daemon=True)
        link=Session(proc,stream)
        guard=Recovery(stream,flag("recover"))
        resume=Resume(stream,link)
        if not prepare_source(proc,stream,link,opened,watch,monitor,request,abort):
            return
        event('source.ready',elapsed_ms=elapsed(opened))
        opened=time.monotonic()
        deadline=opened+25
        warned=False
        startup=True
        last_av=monitor.av_started
        stream.activate(stream.paths[start],gated=True)
        published=True
        request.publish(stream.urls)
        event('queue.resolved',index=start)
        while True:
            watch.mark('monitor.wait')
            if monitor.waitForAbort(.05):
                break
            now=time.monotonic()
            watch.mark('service.poll')
            if request.cancel.is_set() or guard.failed.is_set():
                event('queue.interrupted')
                break
            if startup and monitor.av_started>=opened:
                startup=False
                event('player.av_ready',elapsed_ms=elapsed(opened))
            if startup and not warned and now-opened>=8:
                warned=True
                event('player.av_pending',elapsed_ms=elapsed(opened))
            stopped=monitor.stopped_at
            if stopped>=opened and now-stopped>=.6 and not manual.waiting and not switching:
                event('queue.stop_received',index=current)
                break
            if stream.failure:
                abort('VB-CABLE error: '+stream.failure)
                break
            if now>=report:
                report=now+5
                event('queue.pulse',index=current,blocks=stream.sequence,clients=len(stream.clients),
                      signal=stream.signal,paused=paused,playing=bool(source and source.playing),switching=switching)
            code=proc.poll()
            if code is not None:
                event('source.exit',code=code,elapsed_ms=elapsed(opened))
                abort(error(code))
                break
            index,origin=manual.observe(request.selection,stream,current,switching,
                                        monitor.prefetch,now)
            if manual.waiting and index is None:
                if manual.expired(now):
                    event('queue.reader_timeout',index=manual.target)
                    break
                continue
            if index is None or (switching and index==current):
                if switching and now>deadline:
                    event('queue.eof_timeout',index=current)
                    break
                if current is not None and not switching and now-last_seen>1.5:
                    event('player.left')
                    break
                if current is None and now>deadline:
                    event('queue.inactive')
                    break
                continue
            last_seen=now
            if monitor.av_started>last_av:
                last_av=monitor.av_started
                stream.av_start(index,last_av)
            # Exactly one snapshot after the first stable AVStart. Subsequent
            # mode changes come from Player.OnPropertyChanged notifications.
            if (modes is None and not startup and not switching and
                    not manual.pending and not manual.waiting):
                modes=watch.call('queue.initial_modes',initial_modes)
                if len(rows)>1:
                    watch.call('playlist.initialize',extend_playlist,
                                          playlist,stream,index,rows,watch,audio_item)
            if index!=current:
                event('player.transition',previous=current,index=index,origin=origin)
                if current is not None and not switching and source and not paused:
                    link.command('pause')
                stream.activate(stream.paths[index],gated=True)
                current=index
                source=None
                resume.pending=switching=paused=False
                manual.connected(index,now)
                monitor.prefetch=False
                deadline=now+25
            if now>=deadline and (not source or not source.playing):
                abort('Soloist did not confirm playback of this track.')
                break
            for _ in range(64):
                if link.inbox.empty():
                    break
                msg,marker=link.inbox.get_nowait()
                kind=msg.get('type')
                if kind=='offline' or (kind=='auth_state' and not msg.get('logged_in')):
                    abort('Soloist disconnected. Check pairing.')
                    return
                if kind=='error' or (kind=='command_result' and msg.get('success') is False):
                    event('soloist.error',cmd=msg.get('command'))
                    abort('Soloist rejected a playback command. Check the log and pairing.')
                    return
                if source:
                    source.observe(msg,marker,now,stream,paused,resume)
            if source is None:
                if stream.ready!=stream.active:
                    continue
                if not activated:
                    link.command('activate')
                    link.command('set_volume',volume=100)
                    repeat_mode(link,False)
                    activated=True
                source=SourceState(uris[index])
                link.command('play',uri=source.uri)
                link.command('get_state')
                event('source.start',index=index)
                continue
            if not source.playing:
                continue
            if now>=deadline and not stream.signal and not paused and not monitor.paused:
                abort('No audio signal from CABLE Output. Check Soloist routing.')
                break
            if monitor.paused!=paused:
                paused=monitor.paused
                resume.change(paused,index,now)
                deadline=now+25
                source.idle=None
            resume.tick(now)
            if paused or resume.pending:
                continue
            one=monitor.modes.get('repeat',(modes or {}).get('repeat'))=='one'
            if repeat!=one:
                repeat_mode(link,one)
                repeat=one
            if source.complete(now):
                if source.ended:
                    link.command('pause')
                if one:
                    stream.hold()
                    source=None
                    deadline=now+25
                    event('queue.repeat',index=index)
                else:
                    event('queue.eof',index=index)
                    switching=True
                    deadline=now+15
                    stream.finish()
    finally:
        event('queue.closing',index=current)
        try:
            watch.mark('bridge.close')
            stream.close()
        finally:
            try:
                try:
                    if link:
                        link.close()
                finally:
                    owner.close()
            finally:
                watch.close()
                event('queue.closed')
