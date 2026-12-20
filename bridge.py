"""One WinMM capture per queue. No socket or process I/O under the state lock."""
from lionlog import event, failed, elapsed
import collections
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from cable import capture, BLOCK
from cable import wav, live_packets
from shared import wav_mode
from pcm_levels import Levels
import select

def interrupt(sock):
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

class Stream(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def do_HEAD(self):
        if self.path not in self.server.paths:
            self.send_error(404)
            return
        self.chunked=self.server.short and self.request_version=='HTTP/1.1'
        if self.chunked:
            self.protocol_version='HTTP/1.1'
        self.send_response(200)
        if self.chunked:
            self.send_header('Transfer-Encoding','chunked')
        self.send_header('Content-Type','audio/wav')
        self.send_header('Accept-Ranges','none')
        self.send_header('Cache-Control','no-store')
        self.send_header('Connection','close')
        self.end_headers()
        return True

    def write_audio(self,data):
        if self.chunked:
            data=b'%X\r\n'%len(data)+data+b'\r\n'
        self.wfile.write(data)

    def do_GET(self):
        started=time.monotonic()
        s=self.server
        path=self.path
        sock=self.connection
        sent=0
        try:
            if not self.do_HEAD():
                return
            sock.settimeout(1)
            s.attach(path,sock,started)
            encode=live_packets if s.short else bytes
            self.write_audio(s.header)
            event('http.header',index=s.paths.index(path),format=s.format,elapsed_ms=elapsed(started))
            limit=started+12
            while path!=s.active:
                if not s.listening(path,sock) or time.monotonic()>limit:
                    return
                with s.cv:
                    if s.handoff and s.handoff[0]==path:
                        s.activate(path,s.handoff[1])
                        break
                    s.cv.wait(.05)
                if path!=s.active and time.monotonic()-started>.1:
                    self.write_audio(encode(bytes(BLOCK)))
            with s.cv:
                if path!=s.active or not s.listening(path,sock):
                    return
                last=s.cursor if s.ready!=path and s.cursor is not None else s.sequence
                # FFmpeg may close the first HTTP GET after probing, then reopen it.
                # Preserve the opening samples, including an automatic handoff.
                if s.short:
                    if s.open_cursor is None:
                        s.open_cursor=last
                        s.open_time=started
                    elif not s.av_ready and started-s.open_time<3:
                        last=s.open_cursor
                s.ready=path
                s.cursor=None
            event('http.ready',index=s.paths.index(path),buffered=s.sequence-last)
            meter=Levels(s.paths.index(path))
            last_meter=None
            output_meter=None
            s.prime(path,sock,last)
            last_write=None
            pause_id=s.pause_id
            low=False
            while not s.done.is_set():
                packet=s.next_block(path,sock,last)
                if packet is None:
                    return
                if select.select([sock],[],[],0)[0] and not sock.recv(1,socket.MSG_PEEK):
                    return
                seq,data=packet
                if not data or s.paused:
                    continue
                last=seq
                if not s.signal and any(abs(x)>32 for x in memoryview(data).cast('h')):
                    s.signal=True
                    event('capture.signal',index=s.paths.index(path),http_ms=elapsed(started),block=last)
                self.write_audio(encode(data))
                now=time.monotonic()
                backlog=max(0,s.sequence-last)
                if s.primary.get(path) is sock:
                    if last_write is not None and pause_id==s.pause_id and now-last_write>.085:
                        event('pcm.output_gap',gap_ms=round((now-last_write)*1000),queued_ms=50*backlog)
                    if backlog==0 and not low:
                        event('pcm.reserve_empty',block=last)
                    low=backlog==0
                last_write=now
                pause_id=s.pause_id
                if s.primary.get(path) is sock:
                    current_meter=s.meter
                    if current_meter is not None and current_meter is not last_meter:
                        last_meter=current_meter
                        output_meter=Levels(s.paths.index(path),True,'resume.sent_level')
                        event('resume.output',block=last,index=s.paths.index(path),
                              wait_ms=elapsed(last_meter.started))
                    if current_meter is not None and output_meter and output_meter.windows<100:
                        output_meter.add(data,last)
                    meter.add(data,last)
                sent+=len(data)
                if sent==len(data) or sent//192000!=(sent-len(data))//192000 and sent<=960000:
                    event('http.progress',index=s.paths.index(path),pcm_bytes=sent,elapsed_ms=elapsed(started))
        except OSError as exc:
            failed('http.disconnect',exc)
        finally:
            if getattr(self,'chunked',False):
                try:
                    self.write_audio(b'')
                except OSError:
                    pass
            event('http.end',pcm_bytes=sent,elapsed_ms=elapsed(started))

class Bridge(ThreadingHTTPServer):
    daemon_threads=True
    block_on_close=False
    timeout=.08

    def __init__(self,handler,count):
        self.done=threading.Event()
        self.cv=threading.Condition()
        self.clients=set()
        self.readers={}
        self.primary={}
        self.frames=collections.deque(maxlen=160)
        self.sequence=0
        self.signal=False
        self.active=self.ready=self.failure=None
        self.boundary=None
        self.ended=None
        self.handoff=None
        self.cursor=None
        self.paused=False
        self.floor=0
        self.meter=None
        self.engine='PAPlayer'
        self.short=wav_mode()=='Short blocks'
        self.format='wav-short' if self.short else 'wav'
        self.header=wav()[:36] if self.short else wav()
        self.cold=True
        self.open_cursor=None
        self.av_ready=False
        self.open_time=0
        self.pause_id=0
        self.next_gap_log=0
        self.requests={}
        prefix='/pa-'
        self.paths=[prefix+secrets.token_urlsafe(24)+'.wav' for _ in range(count)]
        super().__init__(('127.0.0.1',0),handler)
        self.urls=['http://127.0.0.1:%s%s'%(self.server_port,p) for p in self.paths]
        event('bridge.start',tracks=count,format=self.format,engine=self.engine)
        self.workers=[]
        for target in (self.serve,self.record):
            t=threading.Thread(target=target,daemon=True)
            self.workers.append(t)
            t.start()

    def serve(self):
        while not self.done.is_set():
            self.handle_request()

    def handle_error(self,request,client_address):
        if not self.done.is_set():
            event('http.error')

    def get_request(self):
        sock,addr=super().get_request()
        sock.settimeout(2)
        with self.cv:
            if self.done.is_set():
                sock.close()
                raise OSError()
            self.clients.add(sock)
        return sock,addr

    def close_request(self,sock):
        with self.cv:
            self.clients.discard(sock)
            for path,group in tuple(self.readers.items()):
                if sock not in group:
                    continue
                group.discard(sock)
                if self.primary.get(path) is sock:
                    if group:
                        self.primary[path]=next(iter(group))
                    else:
                        self.primary.pop(path,None)
                if not group:
                    self.readers.pop(path,None)
                    if self.ready==path:
                        self.ready=None
            self.cv.notify_all()
        super().close_request(sock)

    def playback_snapshot(self):
        # A predicted URL or a second GET is not proof of a playing stream.
        with self.cv:
            readers=tuple(i for i,p in enumerate(self.paths)
                          if p!=self.ended and self.readers.get(p))
            active=self.paths.index(self.active) if self.active in self.paths else None
            ready=active if self.ready==self.active and active in readers else None
            return ready,readers

    def listening(self,path,sock):
        with self.cv:
            return not self.done.is_set() and sock in self.readers.get(path,())

    def attach(self,path,sock,started):
        # A second GET may be a short Kodi probe, not a change of position.
        # Each client consumes the same clocked PCM buffer with its own cursor.
        with self.cv:
            if self.done.is_set():
                return
            group=self.readers.setdefault(path,set())
            if not group:
                self.requests[path]=started
            group.add(sock)
            self.primary.setdefault(path,sock)
            count=len(group)
            self.cv.notify_all()
        event('http.attach',index=self.paths.index(path),clients=count,reader=id(sock)%100000)

    def av_start(self,index,stamp):
        with self.cv:
            request=self.requests.get(self.paths[index])
            if self.active==self.paths[index]:
                self.av_ready=True
                if self.short and self.open_time:
                    request=self.open_time
        if request is not None and stamp>=request:
            event('player.open_time',index=index,format=self.format,engine=self.engine,
                  http_to_av_ms=round((stamp-request)*1000))

    def finish(self,path=None,cursor=None):
        with self.cv:
            self.ended=self.active
            self.handoff=(path,cursor) if path else None
            self.cv.notify_all()

    def activate(self,path,cursor=None):
        with self.cv:
            if self.active==path:
                return
            # Let readers of a finished response drain to EOF normally.
            old=() if self.ended==self.active else self.readers.pop(self.active,())
            self.handoff=None
            self.primary.pop(self.active,None)
            self.active=path
            self.ended=None
            self.ready=None
            self.cursor=cursor
            self.boundary=None
            self.signal=self.paused=False
            self.open_cursor=None
            self.open_time=0
            self.av_ready=False
            self.floor=0
            self.meter=None
            self.cv.notify_all()
        for sock in old:
            interrupt(sock)
        event('bridge.active',index=self.paths.index(path) if path else -1)

    def hold(self,index=None):
        with self.cv:
            self.pause_id+=1
            self.paused=True
            self.cv.notify_all()
            self.meter=Levels(index,True) if index is not None else None

    def release(self,marker,resumed=False):
        with self.cv:
            # Never prime again after a pause or skip.
            self.pause_id+=1
            # After Play, Soloist can produce audio before the state reply.
            # Keep those samples. Skip only whole blocks of digital silence.
            if resumed and self.frames:
                marker=max(marker,self.frames[0][0]-1)
                while marker<self.sequence:
                    seq,data=self.frames[marker+1-self.frames[0][0]]
                    if any(data):
                        break
                    marker=seq
            self.floor=marker
            self.paused=False
            self.cv.notify_all()

    def record(self):
        try:
            event('capture.open',rate=48000,channels=2)
            previous=None
            for data in capture(self.done):
                now=time.monotonic()
                if previous is not None and now-previous>.085 and now>=self.next_gap_log:
                    event('pcm.capture_gap',gap_ms=round((now-previous)*1000),block=self.sequence+1)
                    self.next_gap_log=now+1
                previous=now
                if not self.sequence:
                    event('capture.first',size=len(data))
                if self.done.is_set():
                    break
                with self.cv:
                    self.sequence+=1
                    self.frames.append((self.sequence,data))
                    meter,held=self.meter,self.paused
                    self.cv.notify_all()
                if meter and meter.windows<100:
                    meter.add(data,self.sequence,held)
        except Exception as exc:
            failed('capture.failure',exc)
            self.failure=type(exc).__name__
        finally:
            event('capture.closed',blocks=self.sequence)

    def prime(self,path,sock,last):
        # Open the source immediately, delay only its first PCM response.
        with self.cv:
            if not self.cold or self.active!=path:
                return
            start=time.monotonic()
            self.cv.wait_for(lambda:self.sequence-last>=5 or self.done.is_set() or
                             self.active!=path or self.ended==path or self.paused or
                             sock not in self.readers.get(path,()),.45)
            if self.active!=path or sock not in self.readers.get(path,()) or not self.cold:
                return
            self.cold=False
            buffered=max(0,self.sequence-last)
        event('pcm.primed',buffered_ms=50*buffered,wait_ms=elapsed(start))

    def next_block(self,path,sock,last):
        # WinMM is the only clock. Hand the cold reserve to Kodi immediately
        # and wake each reader only as new samples arrive.
        with self.cv:
            self.cv.wait_for(lambda:self.done.is_set() or self.ended==path or (not self.paused and self.sequence>last)
                             or sock not in self.readers.get(path,()) or self.active!=path,.2)
            if self.done.is_set() or sock not in self.readers.get(path,()) or self.active!=path:
                return None
            if self.ended==path:
                return None
            last=max(last,self.floor)
            if self.paused or self.sequence<=last:
                return last,None
            if self.boundary is not None and last>=self.boundary:
                self.cv.wait(.05)
                return last,None
            seq,data=self.frames[max(0,last+1-self.frames[0][0])]
            return seq,data

    def close(self):
        start=time.monotonic()
        event('bridge.close',clients=len(self.clients),readers=len(self.readers))
        self.done.set()
        with self.cv:
            self.readers.clear()
            self.primary.clear()
            sockets=tuple(self.clients)
            self.cv.notify_all()
        for sock in sockets:
            interrupt(sock)
        deadline=time.monotonic()+1.3
        for worker in self.workers:
            worker.join(max(0,deadline-time.monotonic()))
        self.server_close()
        event('bridge.closed',alive=sum(w.is_alive() for w in self.workers),elapsed_ms=elapsed(start))
