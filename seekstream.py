from lionlog import event, failed, elapsed
"""Finite PCM response for Kodi. Audio stays live and is never written to disk."""
import re
import struct
import time
from cable import RATE, BLOCK, wav
import select
import socket
from bridge import Stream

BPM = RATE * 4 // 1000
HEADER = 44

def bounds(value, length):
    if not value:
        return 0,length
    match=re.fullmatch(r'bytes=(\d*)-(\d*)',value.strip(),re.I)
    if not match or not any(match.groups()):
        raise ValueError()
    first,last=match.groups()
    if not first:
        start,end=max(0,length-int(last)),length
    else:
        start=int(first)
        end=min(length,int(last)+1) if last else length
    if start>=end:
        raise ValueError()
    return start,end

def header(length):
    data=bytearray(wav())
    struct.pack_into('<I',data,4,length-8)
    struct.pack_into('<I',data,40,length-HEADER)
    return bytes(data)

class SeekStream(Stream):
    def do_HEAD(self):
        index=self.server.paths.index(self.path) if self.path in self.server.paths else -1
        length=self.server.sizes.get(self.path)
        event('http.open',method=self.command,index=index,reader=id(self.connection)%100000,finite=bool(length))
        if not length:
            return super().do_HEAD()
        value=self.headers.get('Range')
        try:
            self.pos,self.end=bounds(value,length)
        except ValueError:
            event('http.invalid_range')
            self.send_response(416)
            self.send_header('Content-Range','bytes */%d'%length)
            self.end_headers()
            return False
        self.request_start=self.pos
        event('http.range',start=self.pos,end=self.end,status=206 if value else 200)
        self.send_response(206 if value else 200)
        if value:
            self.send_header('Content-Range','bytes %d-%d/%d'%(self.pos,self.end-1,length))
        self.send_header('Content-Length',str(self.end-self.pos))
        self.send_header('Content-Type','audio/wav')
        self.send_header('Accept-Ranges','bytes')
        self.send_header('Cache-Control','no-store')
        self.send_header('Connection','close')
        self.end_headers()
        return True

    def send_block(self,data):
        part=data if self.end==float('inf') else data[:self.end-self.pos]
        self.wfile.write(part)
        self.pos+=len(part)

    def do_GET(self):
        started=time.monotonic()
        try:
            if not self.do_HEAD():
                return
            self.connection.settimeout(1.0)
            self.serve_audio()
        except (OSError,ConnectionError,TimeoutError) as exc:
            failed('http.disconnect',exc)
            # Kodi routinely disconnects a reader during seek, skip or Stop.
            return
        except Exception as exc:
            failed('http.failure',exc)
            if self.path==self.server.active and not self.server.done.is_set():
                self.server.failure=type(exc).__name__

        finally:
            event('http.end',reader=id(self.connection)%100000,pos=getattr(self,'pos',0),elapsed_ms=elapsed(started))

    def disconnected(self):
        if select.select([self.connection],[],[],0)[0]:
            return not self.connection.recv(1,socket.MSG_PEEK)
        return False

    def serve_audio(self):
        s=self.server
        path=self.path
        length=s.sizes.get(path)
        if length:
            if self.pos<HEADER:
                self.send_block(header(length)[self.pos:])
            if self.pos>=self.end:
                return
            if (path!=s.active or not s.signal) and self.pos>HEADER and self.end-self.pos<=131072:
                self.send_block(bytes(self.end-self.pos))
                return
        else:
            self.wfile.write(wav())
            self.pos,self.end=HEADER,float('inf')
        offset=self.pos-HEADER
        sock=self.connection
        s.attach(path,sock)
        deadline=time.monotonic()+12
        while path!=s.active:
            if (s.done.is_set() or not s.listening(path,sock) or
                    self.disconnected() or time.monotonic()>deadline):
                return
            # Kodi can request more than 7 buffers before the player changes URL.
            self.send_block(bytes(BLOCK))
            if self.pos>=self.end:
                return
            s.done.wait(.05)
        if s.done.is_set() or not s.listening(path,sock):
            return
        event('http.ready',index=s.paths.index(path),reader=id(sock)%100000,offset=offset)
        with s.cv:
            if s.active!=path or sock not in s.readers.get(path,()):
                return
            s.ready=path
        if length and s.finished==path and offset==0:
            s.restart=path
            s.finished=None
        elif (length and s.source==path and self.pos>=HEADER and
              self.headers.get('Range','').lower().startswith('bytes='+str(self.pos)+'-')
              and self.end==length and self.pos==self.request_start):
            s.finished=None
            event('seek.request',ms=offset//BPM)
            s.seek(path,sock,offset//BPM)
        last=s.sequence
        skip=offset%4
        gate=time.monotonic()+1.2
        while not s.done.is_set():
            packet=s.next_block(path,sock,last)
            if packet is None or self.disconnected():
                return
            last,data=packet
            if data is None:
                if time.monotonic()>gate and not s.signal:
                    s.failure='No capture data'
                    return
                continue
            if s.paused:
                # A paused decoder may still need a small read to finish a seek.
                if self.pos-HEADER-offset>=BLOCK*4:
                    continue
                data=bytes(len(data))
            if not s.signal:
                if any(abs(x)>32 for x in memoryview(data).cast('h')):
                    s.signal=True
                    event('capture.signal',index=s.paths.index(path))
                elif length and not s.paused and time.monotonic()<gate:
                    continue
            self.send_block(data[skip:])
            skip=0
            if self.pos>=self.end:
                if self.end==length and s.primary.get(path) is sock:
                    event('http.eof',index=s.paths.index(path))
                    s.finished=path
                return
