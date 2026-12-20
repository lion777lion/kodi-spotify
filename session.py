"""One loopback Soloist connection. No blocking socket I/O on Kodi's thread."""
import base64
import hashlib
import json
import os
import queue
import select
import socket
import struct
import threading
import time
from lionlog import event, failed
from shared import read

def send(sock, payload, opcode=1):
    mask=os.urandom(4)
    n=len(payload)
    head=bytes([128|opcode,128|min(n,126)])
    if n>=126:
        head+=struct.pack('!H',n)
    sock.sendall(head+mask+bytes(v^mask[i%4] for i,v in enumerate(payload)))

def receive(sock,n):
    buf=bytearray()
    while len(buf)<n:
        chunk=sock.recv(n-len(buf))
        if not chunk:
            raise ConnectionError()
        buf.extend(chunk)
    return bytes(buf)

def connect(port):
    sock=socket.create_connection(('127.0.0.1',port),timeout=1)
    try:
        key=base64.b64encode(os.urandom(16)).decode()
        sock.sendall(('GET / HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nUpgrade: websocket\r\n'
                      'Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n'
                      'Sec-WebSocket-Version: 13\r\n\r\n'%(port,key)).encode())
        head=bytearray()
        while not head.endswith(b'\r\n\r\n'):
            if len(head)>8192:
                raise ValueError()
            head.extend(receive(sock,1))
        lines=head.decode('ascii').split('\r\n')
        headers={k.lower():v.strip() for k,v in (l.split(':',1) for l in lines if ':' in l)}
        expected=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
        if lines[0].split()[1]!='101' or headers.get('sec-websocket-accept')!=expected:
            raise ValueError()
        return sock
    except Exception:
        sock.close()
        raise

class Session:
    def __init__(self,proc,stream):
        self.proc=proc
        self.stream=stream
        self.inbox=queue.Queue()
        self.outbox=queue.Queue()
        self.done=threading.Event()
        self.closing=threading.Event()
        self.flushed=threading.Event()
        self.play_sent=False
        self.worker=threading.Thread(target=self.run,daemon=True)
        self.worker.start()

    def command(self,name,**kw):
        event('soloist.command',cmd=name)
        self.outbox.put(dict(type='command',command=name,**kw))

    def close(self):
        if getattr(self.proc,'reused',False) and self.worker.is_alive() and self.play_sent:
            self.closing.set()
            self.command('pause')
            self.flushed.wait(.25)
        self.done.set()
        self.worker.join(.25)

    def run(self):
        try:
            until=time.monotonic()+7
            while not self.done.wait(.05):
                code=self.proc.poll()
                if code is not None:
                    event('soloist.early_exit',code=code)
                    self.inbox.put((dict(type='offline',code=code),0))
                    return
                if time.monotonic()>until:
                    raise TimeoutError()
                try:
                    pid=read('data/soloist.pid').strip()
                    if pid.isdigit() and pid!=str(self.proc.pid).encode():
                        continue
                    port=int(read('data/ws.port'))
                    if getattr(self.proc,'reused',False) and (port!=self.proc.port or not pid.isdigit()):
                        continue
                    if not 0<port<65536:
                        continue
                    sock=connect(port)
                    break
                except (ValueError,OSError):
                    continue
            else:
                return
            with sock:
                event('soloist.connected')
                self.loop(sock)
        except Exception as exc:
            if not self.done.is_set():
                failed('soloist.connection_error',exc)
                self.inbox.put((dict(type='offline'),0))

    def loop(self,sock):
        message=bytearray()
        while not self.done.is_set():
            while not self.outbox.empty():
                cmd=self.outbox.get_nowait()
                stamp=int(time.time()*1000)
                marker=self.stream.sequence
                send(sock,json.dumps(cmd).encode())
                event('soloist.sent',cmd=cmd['command'],block=marker)
                if cmd['command']=='play' and 'uri' in cmd:
                    self.play_sent=True
                    self.inbox.put((dict(type='start_sent',uri=cmd['uri']),marker))
                if cmd['command']=='play' and 'uri' not in cmd:
                    self.inbox.put((dict(type='resume_sent',timestamp_ms=stamp),marker))
                if cmd['command']=='pause' and self.closing.is_set():
                    self.flushed.set()
            if not select.select([sock],[],[],.04)[0]:
                continue
            kind,n=receive(sock,2)
            op=kind&15
            if n&128 or op==8:
                raise ConnectionError()
            if n==126:
                n=int.from_bytes(receive(sock,2),'big')
            elif n==127:
                n=int.from_bytes(receive(sock,8),'big')
            if n+len(message)>2097152:
                raise ValueError()
            data=receive(sock,n)
            if op==9:
                send(sock,data,10)
            elif op in (0,1):
                message.extend(data)
                if kind&128:
                    msg=json.loads(message)
                    message.clear()
                    self.inbox.put((msg,self.stream.sequence))
