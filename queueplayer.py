"""One loopback WAV per playlist entry. Only the active URL may open WinMM."""
import json

import time
import xbmc

from shared import PROP, track_id, launch, stop, error, audio_item
from bridge import Bridge, Stream
from cable import device, capture, wav, BLOCK

class QueueStream(Stream):
    def do_GET(self):
        if not self.do_HEAD():
            return
        s = self.server
        self.connection.settimeout(3)
        try:
            self.wfile.write(wav())
            # Kodi can probe a URL before it becomes the current file.
            while not s.done.is_set() and self.path != s.active:
                self.wfile.write(bytes(BLOCK))
                time.sleep(.05)
            with s.lock:
                if s.done.is_set() or self.path != s.active:
                    return
                blocks = capture(s.done)
                try:
                    for data in blocks:
                        if self.path != s.active:
                            return
                        self.wfile.write(data)
                        s.ready = self.path
                        if not s.signal and any(abs(x)>32 for x in memoryview(data).cast('h')):
                            s.signal = True
                finally:
                    blocks.close()
        except (ConnectionError,TimeoutError):
            pass
        except Exception as exc:
            if self.path == s.active:
                s.failure = type(exc).__name__

def play_page(request, window, monitor, notify):
    start, rows, token = json.loads(request)
    if not 0 <= start < len(rows) <= 50 or not all(t and track_id(t)==t for t,_,_ in rows):
        raise ValueError()
    device()
    player = xbmc.Player()
    playlist = xbmc.PlayList(xbmc.PLAYLIST_MUSIC)
    stream = Bridge(QueueStream,len(rows))
    proc = None
    current = None
    try:
        reply = PROP+'.response.'+token
        window.setProperty(reply+'.sent','1')
        window.setProperty(reply,stream.urls[start])
        # Wait until Kodi finishes resolving the selected plugin item. Only then
        # can we attach its siblings without racing the original PlayMedia call.
        initialized = len(rows)==1
        deadline = time.monotonic()+25
        end = None
        switching = False
        while not monitor.waitForAbort(.1):
            window.setProperty(PROP+'.alive',str(time.time()))
            if window.getProperty(PROP):
                break
            now = time.monotonic()
            try:
                url = player.getPlayingFile().split('|')[0] if player.isPlaying() else ''
            except RuntimeError:
                url = ''
            if url not in stream.urls:
                if current is not None and not switching:
                    stop(proc)
                    proc = None
                    stream.active = None
                    current = None
                    deadline = now+2
                if now > deadline:
                    break
                continue
            index = stream.urls.index(url)
            if not initialized:
                initialized = True
                # A single-item music queue is common. Keep its stream alive
                # when the selected track is already at the start of the page.
                if (start==0 and playlist.size()==1 and playlist.getposition()==0
                        and playlist[0].getPath().split('|')[0] == stream.urls[0]):
                    for path,row in zip(stream.urls[1:],rows[1:]):
                        playlist.add(path,audio_item(path,row))
                else:
                    playlist.clear()
                    for path,row in zip(stream.urls,rows):
                        playlist.add(path,audio_item(path,row))
                    player.play(playlist,startpos=start)
                    deadline = now+25
                    continue
            if index != current:
                stop(proc)
                proc = None
                current = index
                stream.ready = None
                stream.signal = False
                stream.active = stream.paths[index]
                deadline = now+25
                end = None
                switching = False
            if switching:
                if now > deadline:
                    notify('Kodi did not advance to the next track.')
                    break
                continue
            if stream.failure:
                notify('VB-CABLE error: '+stream.failure)
                break
            if proc is None:
                if stream.ready == stream.active:
                    proc = launch(rows[index][0])
                    deadline = now+60
                elif now > deadline:
                    notify('Kodi could not open the track stream.')
                    break
                continue
            code = proc.poll()
            if code is None:
                if now > deadline and not stream.signal:
                    notify('No signal on CABLE Output. Check the Soloist audio device.')
                    break
                continue
            if code:
                notify(error(code))
                break
            if end is None:
                end = now+1.5
            if now >= end and not xbmc.getCondVisibility("Player.Paused"):
                if xbmc.getCondVisibility('Playlist.IsRepeatOne'):
                    # The WAV endpoint stays open. Repeat the source directly,
                    # without waiting for Kodi to select a different URL.
                    stream.signal = False
                    proc = launch(rows[index][0])
                    end = None
                    deadline = now+60
                    continue
                pos = playlist.getposition()
                if len(rows)==1 or (pos if pos>=0 else index)+1 >= len(rows):
                    break
                switching = True
                deadline = now+15
                player.playnext()
    finally:
        try:
            stop(proc)
        finally:
            try:
                if not window.getProperty(PROP).startswith('[') and player.isPlaying() and player.getPlayingFile().split('|')[0] in stream.urls:
                    player.stop()
            except RuntimeError:
                pass
            stream.close()
