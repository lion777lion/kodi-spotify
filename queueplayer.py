from lionlog import event, failed, elapsed
"""One loopback WAV per playlist entry. Only the active URL may open WinMM."""
import json
from lionlog import Watch

import time
import xbmc

from shared import PROP, track_id, launch, stop, error, audio_item
from bridge import Bridge
from seekstream import SeekStream, BPM, HEADER
from shared import duration, control
from cable import device

def play_page(request, window, monitor, notify):
    start, rows, token = json.loads(request)
    if not 0 <= start < len(rows) <= 50 or not all(t and track_id(t)==t for t,*_ in rows):
        raise ValueError()
    event('queue.open',size=len(rows),start=start,request=token[:6])
    device()
    event('cable.detected')
    player = xbmc.Player()
    playlist = xbmc.PlayList(xbmc.PLAYLIST_MUSIC)
    stream = Bridge(SeekStream,len(rows))
    stream.sizes = {path:HEADER+BPM*duration(row) for path,row in zip(stream.paths,rows) if duration(row)}
    event('queue.mode',finite=len(stream.sizes),live=len(rows)-len(stream.sizes))
    watch=Watch()
    last_report=0
    last_code=None
    def begin(i):
        if stream.active in stream.sizes:
            process=launch(rows[i][0],control=True)
            stream.source=stream.active
            return process
        return launch(rows[i][0])
    current_pause=False
    proc = None
    current = None
    opened=time.monotonic()
    initial=True
    first_reader=None
    def abort_audio(reason):
        event('queue.abort',reason=reason)
        if current is not None and not window.getProperty(PROP):
            watch.mark('player.stop_request')
            xbmc.executebuiltin('PlayerControl(Stop)',False)
    try:
        reply = PROP+'.response.'+token
        # Only the URL from this resolve is eligible to start before OnAVStart.
        # Other connections can be Kodi prefetches.
        stream.activate(stream.paths[start])
        window.setProperty(reply+'.sent','1')
        window.setProperty(reply,stream.urls[start])
        event('queue.resolved',index=start)
        # Wait until Kodi finishes resolving the selected plugin item. Only then
        # can we attach its siblings without racing the original PlayMedia call.
        initialized = len(rows)==1
        deadline = time.monotonic()+25
        end = None
        switching = False
        while not monitor.waitForAbort(.1):
            watch.mark('service.poll')
            window.setProperty(PROP+'.alive',str(time.time()))
            if window.getProperty(PROP):
                event('queue.interrupted')
                break
            now = time.monotonic()
            stopped=getattr(monitor,'stopped_at',0)
            if isinstance(stopped,(int,float)) and stopped>=opened and now-stopped>=.15:
                event('queue.stop_received',index=current,wait_ms=elapsed(stopped))
                break
            if now-last_report>=5:
                last_report=now
                event('queue.pulse',index=current,blocks=stream.sequence,clients=len(stream.clients),readers=len(stream.readers),
                      ready=bool(stream.ready),signal=stream.signal,paused=stream.paused,process=proc is not None,
                      switching=switching,finished=bool(stream.finished))
            if initial and proc is None and stream.ready==stream.paths[start] and stream.active in stream.readers:
                if first_reader is None:
                    first_reader=now
                elif now-first_reader>=.15:
                    event('source.early_start',index=start)
                    watch.mark('source.launch')
                    proc=begin(start)
            watch.mark('player.getPlayingFile')
            try:
                url = player.getPlayingFile().split('|')[0] if player.isPlaying() else ''
            except RuntimeError:
                url = ''
            watch.mark('player.check')
            if url not in stream.urls:
                if initial and proc is not None and stream.active not in stream.readers:
                    event('source.startup_disconnected')
                    break
                if current is not None and not switching:
                    event('player.left',other=bool(url),signal=stream.signal)
                    stream.activate(None)
                    stop(proc)
                    proc = None
                    current = None
                    deadline = now+2
                if now > deadline:
                    event('queue.inactive',other=bool(url))
                    break
                continue
            index = stream.urls.index(url)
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
            if index != current:
                event('player.transition',previous=current,index=index,previous_signal=stream.signal,requested=switching)
                if not initial or index!=start:
                    stream.activate(stream.paths[index])
                    stop(proc)
                    proc=None
                initial=False
                current = index
                last_code=None
                event('player.track',index=index,finite=stream.active in stream.sizes)
                current_pause = False
                deadline = now+(60 if proc is not None else 25)
                end = None
                switching = False
            if switching:
                if now > deadline:
                    notify('Kodi did not advance to the next track.')
                    break
                continue
            if stream.warning:
                event('stream.warning')
                notify(stream.warning)
                stream.warning=None
            if stream.restart==stream.active:
                event('queue.restart')
                stream.restart=None
                stop(proc)
                proc=None
                stream.source=None
                current_pause=stream.paused=False
                stream.signal=False
                last_code=None
                end=None
                deadline=now+25
            if stream.failure:
                event('stream.failure',failure=stream.failure)
                abort_audio('audio_error')
                notify('VB-CABLE error: '+stream.failure)
                break
            if proc is None:
                if stream.ready == stream.active and stream.active in stream.readers:
                    watch.mark('source.launch')
                    proc = begin(index)
                    deadline = now+60
                elif now > deadline:
                    event('stream.ready_timeout')
                    abort_audio('open_timeout')
                    notify('Kodi could not open the track stream.')
                    break
                continue
            code = proc.poll()
            if code!=last_code:
                event('source.exit',index=index,code=code)
                last_code=code
            if code is None:
                watch.mark('player.pause_state')
                paused=xbmc.getCondVisibility('Player.Paused')
                if paused!=current_pause:
                    event('player.pause',enabled=paused)
                    current_pause=paused
                    if stream.active in stream.sizes:
                        watch.mark('soloist.pause_resume')
                        if paused:
                            stream.paused=control('pause')
                        elif stream.paused:
                            resumed=control('play')
                            stream.paused=False
                            if not resumed:
                                notify('Soloist could not resume playback.')
                if paused:
                    deadline=now+60
                if now > deadline and not stream.signal:
                    event('capture.no_signal')
                    abort_audio('silent_timeout')
                    notify('No signal on CABLE Output. Check the Soloist audio device.')
                    break
                continue
            if code:
                abort_audio('process_failure')
                notify(error(code))
                break
            if not stream.signal:
                if end is None:
                    end=now+1
                if now<end:
                    continue
                event('queue.abort_silent',index=index)
                abort_audio('silent_exit')
                notify('Soloist exited without audio. Check CABLE Input and the Lion Stream log.')
                break
            if stream.finished==stream.active:
                # The finite stream has reached EOF. Kodi handles auto-next,
                # shuffle and repeat. Do not send a second next command.
                continue
            if end is None:
                end = now+1.5
                event('source.drain',signal=stream.signal)
            if now >= end and not xbmc.getCondVisibility("Player.Paused"):
                if stream.active in stream.sizes:
                    # Drain the small remaining audio buffer and let Kodi see EOF.
                    if now-end < 4:
                        continue
                    if xbmc.getCondVisibility('Playlist.IsRepeatOne'):
                        event('queue.repeat_finite',index=index)
                        pos=playlist.getposition()
                        if pos<0:
                            player.play(url,audio_item(url,rows[index]))
                        else:
                            player.playselected(pos)
                        end=now+15
                        stream.finished=stream.active
                        continue
                if xbmc.getCondVisibility('Playlist.IsRepeatOne'):
                    # The WAV endpoint stays open. Repeat the source directly,
                    # without waiting for Kodi to select a different URL.
                    event('queue.repeat',index=index)
                    last_code=None
                    stream.signal = False
                    watch.mark('source.launch')
                    proc = begin(index)
                    end = None
                    deadline = now+60
                    continue
                pos = playlist.getposition()
                if len(rows)==1 or (pos if pos>=0 else index)+1 >= len(rows):
                    break
                switching = True
                deadline = now+15
                event('queue.auto_next',index=index,pos=pos)
                watch.mark('player.playnext')
                player.playnext()
    finally:
        # Interrupt reads first. A Stop issued by Kodi must not be re-entered.
        try:
            event('queue.closing',index=current)
            watch.mark('bridge.close')
            stream.close()
        finally:
            try:
                watch.mark('source.stop')
                stop(proc)
            finally:
                watch.close()
                event('queue.closed')
