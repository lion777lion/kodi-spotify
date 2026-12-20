from lionlog import event, failed, elapsed
"""One WinMM capture per queue. No socket or process I/O under the state lock."""
import collections
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from cable import capture, BLOCK
from shared import control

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
        self.send_response(200)
        self.send_header('Content-Type','audio/wav')
        self.send_header('Accept-Ranges','none')
        self.send_header('Cache-Control','no-store')
        self.send_header('Connection','close')
        self.end_headers()
        return True

class Bridge(ThreadingHTTPServer):
    daemon_threads=True
    block_on_close=False
    timeout=.08

    def __init__(self,handler,count):
        self.done=threading.Event()
        self.cv=threading.Condition()
        self.clients=set()
        self.readers={}
        self.frames=collections.deque(maxlen=12)
        self.sequence=0
        self.signal=False
        self.active=self.ready=self.failure=None
        self.source=self.finished=self.restart=self.warning=None
        self.pending=None
        self.paused=False
        self.sizes={}
        self.paths=['/'+secrets.token_urlsafe(24)+'.wav' for _ in range(count)]
        super().__init__(('127.0.0.1',0),handler)
        self.urls=['http://127.0.0.1:%s%s'%(self.server_port,p) for p in self.paths]
        event('bridge.start',tracks=count)
        self.workers=[]
        for target in (self.serve,self.record,self.commands):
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
            for path,reader in tuple(self.readers.items()):
                if reader is sock:
                    self.readers.pop(path)
            self.cv.notify_all()
        super().close_request(sock)

    def replace(self,path,sock):
        with self.cv:
            old=self.readers.get(path)
            self.readers[path]=sock
            self.cv.notify_all()
        if old is not None and old is not sock:
            event('http.replace',index=self.paths.index(path))
            interrupt(old)

    def activate(self,path):
        with self.cv:
            old=self.readers.pop(self.active,None) if self.active!=path else None
            self.pending=None
            self.active=path
            self.source=self.ready=self.finished=self.restart=None
            self.signal=self.paused=False
            self.cv.notify_all()
        interrupt(old)
        event('bridge.active',index=self.paths.index(path) if path else -1)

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
            self.cv.wait_for(lambda:self.done.is_set() or self.sequence>last
                             or self.readers.get(path) is not sock or self.active!=path,.2)
            if self.done.is_set() or self.readers.get(path) is not sock or self.active!=path:
                return None
            if self.sequence<=last:
                return last,None
            return self.frames[max(0,last+1-self.frames[0][0])]

    def seek(self,path,sock,ms):
        event=threading.Event()
        with self.cv:
            if self.active!=path or self.readers.get(path) is not sock:
                return
            if self.pending:
                self.pending[3].set()
            self.pending=(path,sock,ms,event)
            self.cv.notify_all()
        # A slow controller cannot hold up an HTTP request indefinitely.
        event.wait(.45)

    def commands(self):
        while not self.done.is_set():
            with self.cv:
                self.cv.wait_for(lambda:self.done.is_set() or self.pending is not None,.3)
                job=self.pending
                self.pending=None
            if not job:
                continue
            path,sock,ms,event=job
            try:
                if not self.done.is_set() and self.active==path and self.readers.get(path) is sock:
                    if not control('seek',ms) and self.active==path and not self.done.is_set():
                        self.warning='Soloist rejected the seek. Turn off Seekable playback if necessary.'
            finally:
                event.set()

    def close(self):
        start=time.monotonic()
        event('bridge.close',clients=len(self.clients),readers=len(self.readers))
        self.done.set()
        with self.cv:
            if self.pending:
                self.pending[3].set()
            self.pending=None
            self.readers.clear()
            sockets=tuple(self.clients)
            self.cv.notify_all()
        for sock in sockets:
            interrupt(sock)
        deadline=time.monotonic()+1.3
        for worker in self.workers:
            worker.join(max(0,deadline-time.monotonic()))
        self.server_close()
        event('bridge.closed',alive=sum(w.is_alive() for w in self.workers),elapsed_ms=elapsed(start))
