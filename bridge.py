from lionlog import event, failed, elapsed
"""One WinMM capture per queue. No socket or process I/O under the state lock."""
import collections
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from cable import capture, BLOCK
from cable import wav, caf
from shared import container, mime
import math
import select

def interrupt(sock):
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

class Levels:
    """Meter the primary outgoing PCM stream. Samples pass through unchanged."""
    def __init__(self,index):
        self.index=index
        self.samples=self.power=self.peak=self.clipped=self.windows=0

    def add(self,data):
        samples=memoryview(data).cast('h')
        if not samples:
            return
        self.peak=max(self.peak,max(samples),-min(samples))
        self.power+=sum(v*v for v in samples)
        self.samples+=len(samples)
        if self.peak>=32767:
            self.clipped+=sum(v in (-32768,32767) for v in samples)
        if self.samples>=96000:
            self.windows+=1
            if self.windows<=5 or self.windows%10==0 or self.clipped:
                def db(x):
                    return round(20*math.log10(x/32768),1) if x else 'silence'
                event('pcm.level',index=self.index,second=self.windows,peak_dbfs=db(self.peak),
                      rms_dbfs=db(math.sqrt(self.power/self.samples)),full_scale=self.clipped)
            self.samples=self.power=self.peak=self.clipped=0

class Stream(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def do_HEAD(self):
        if self.path not in self.server.paths:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header('Content-Type',mime(self.path))
        self.send_header('Accept-Ranges','none')
        self.send_header('Cache-Control','no-store')
        self.send_header('Connection','close')
        self.end_headers()
        return True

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
            self.wfile.write(s.header)
            s.attach(path,sock)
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
                    self.wfile.write(bytes(BLOCK))
            with s.cv:
                if path!=s.active or not s.listening(path,sock):
                    return
                last=s.cursor if s.ready!=path and s.cursor is not None else s.sequence
                s.ready=path
                s.cursor=None
            event('http.ready',index=s.paths.index(path),buffered=s.sequence-last)
            meter=Levels(s.paths.index(path))
            while not s.done.is_set():
                packet=s.next_block(path,sock,last)
                if packet is None:
                    return
                if select.select([sock],[],[],0)[0] and not sock.recv(1,socket.MSG_PEEK):
                    return
                last,data=packet
                if not data or s.paused or last<=s.floor:
                    continue
                if not s.signal and any(abs(x)>32 for x in memoryview(data).cast('h')):
                    s.signal=True
                    event('capture.signal',index=s.paths.index(path))
                self.wfile.write(data)
                if s.primary.get(path) is sock:
                    meter.add(data)
                sent+=len(data)
                if sent==len(data) or sent//192000!=(sent-len(data))//192000 and sent<=960000:
                    event('http.progress',index=s.paths.index(path),pcm_bytes=sent,elapsed_ms=elapsed(started))
        except OSError as exc:
            failed('http.disconnect',exc)
        finally:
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
        self.warning=None
        self.boundary=None
        self.ended=None
        self.handoff=None
        self.cursor=None
        self.paused=False
        self.floor=0
        self.format=container()
        self.header=caf() if self.format=='caf' else wav()
        self.paths=['/'+secrets.token_urlsafe(24)+'.'+self.format for _ in range(count)]
        super().__init__(('127.0.0.1',0),handler)
        self.urls=['http://127.0.0.1:%s%s'%(self.server_port,p) for p in self.paths]
        event('bridge.start',tracks=count,format=self.format)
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
            self.warning='Local audio connection closed unexpectedly.'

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

    def attach(self,path,sock):
        # A second GET may be a short Kodi probe, not a change of position.
        # Each client consumes the same clocked PCM buffer with its own cursor.
        with self.cv:
            if self.done.is_set():
                return
            group=self.readers.setdefault(path,set())
            group.add(sock)
            self.primary.setdefault(path,sock)
            count=len(group)
            self.cv.notify_all()
        event('http.attach',index=self.paths.index(path),clients=count,reader=id(sock)%100000)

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
            self.signal=False
            self.paused=cursor is None
            self.floor=cursor if cursor is not None else self.sequence
            self.cv.notify_all()
        for sock in old:
            interrupt(sock)
        event('bridge.active',index=self.paths.index(path) if path else -1)

    def hold(self):
        with self.cv:
            self.paused=True
            self.floor=self.sequence
            self.cv.notify_all()

    def release(self,marker):
        with self.cv:
            self.floor=max(self.floor,marker)
            self.paused=False
            self.cv.notify_all()

    def record(self):
        try:
            event('capture.open',rate=48000,channels=2)
            for data in capture(self.done):
                if not self.sequence:
                    event('capture.first',size=len(data))
                if self.done.is_set():
                    break
                with self.cv:
                    self.sequence+=1
                    self.frames.append((self.sequence,data))
                    self.cv.notify_all()
        except Exception as exc:
            failed('capture.failure',exc)
            self.failure=type(exc).__name__
        finally:
            event('capture.closed',blocks=self.sequence)

    def next_block(self,path,sock,last):
        with self.cv:
            self.cv.wait_for(lambda:self.done.is_set() or self.ended==path or (not self.paused and self.sequence>max(last,self.floor))
                             or sock not in self.readers.get(path,()) or self.active!=path,.2)
            if self.done.is_set() or sock not in self.readers.get(path,()) or self.active!=path:
                return None
            if self.ended==path:
                return None
            if self.paused:
                return last,None
            last=max(last,self.floor)
            if self.sequence<=last:
                return last,None
            if self.boundary is not None and last>=self.boundary:
                self.cv.wait(.05)
                return last,None
            return self.frames[max(0,last+1-self.frames[0][0])]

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
