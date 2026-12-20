"""Finite PCM response for Kodi. Audio stays live and is never written to disk."""
import re
import struct
import time
from cable import RATE, BLOCK, wav, capture
from shared import control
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
        length=self.server.sizes.get(self.path)
        if not length:
            return super().do_HEAD()
        value=self.headers.get('Range')
        try:
            self.pos,self.end=bounds(value,length)
        except ValueError:
            self.send_response(416)
            self.send_header('Content-Range','bytes */%d'%length)
            self.end_headers()
            return False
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
        part=data[:self.end-self.pos]
        self.wfile.write(part)
        self.pos+=len(part)

    def serve_audio(self):
        s=self.server
        path=self.path
        length=s.sizes[path]
        if self.pos<HEADER:
            self.send_block(header(length)[self.pos:])
        if self.pos>=self.end:
            return
        # A player may look for trailing tags before it starts playback.
        if (path!=s.active or not s.signal) and self.pos>HEADER and self.end-self.pos<=131072:
            self.send_block(bytes(self.end-self.pos))
            return
        offset=self.pos-HEADER
        reader=object()
        s.readers[path]=reader
        def valid():
            return not s.done.is_set() and s.readers.get(path) is reader
        while valid() and path!=s.active and self.pos<self.end:
            # Avoid filling the next track with silence during Kodi prefetch.
            if s.active is None or self.pos<HEADER+7*BLOCK:
                self.send_block(bytes(BLOCK))
            time.sleep(.05)
        if not valid() or self.pos>=self.end:
            return
        with s.lock:
            if not valid() or path!=s.active:
                return
            s.ready=path
            if s.finished==path and offset==0:
                s.restart=path
                s.finished=None
            elif s.source==path and (offset or s.signal):
                # Translate Kodi's PCM byte position into the Soloist time base.
                s.finished=None
                if not control('seek',offset//BPM):
                    s.warning='Soloist rejected the seek. Check the Soloist version or turn off Seekable playback.'
                else:
                    time.sleep(.12)
            blocks=capture(s.done)
            gate=time.monotonic()+8
            skip=offset%4
            try:
                for data in blocks:
                    if not valid() or path!=s.active:
                        return
                    if s.paused:
                        continue
                    if not s.signal:
                        if any(abs(x)>32 for x in memoryview(data).cast('h')):
                            s.signal=True
                        elif time.monotonic()<gate:
                            continue
                    self.send_block(data[skip:])
                    skip=0
                    if self.pos>=self.end:
                        if self.end==length:
                            s.finished=path
                        return
            finally:
                blocks.close()
