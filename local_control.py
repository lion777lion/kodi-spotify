"""Authenticated loopback control. HTTP workers never call the Kodi player."""
import json
import time
import queue
import secrets
import threading
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from shared import read, save
from lionlog import event, failed

ENDPOINT = 'control045.json'
LOCAL = '127.0.0.1'


class Unavailable(Exception):
    pass


def call(action, **data):
    conn = None
    try:
        port, token = json.loads(read(ENDPOINT))
        conn = HTTPConnection(LOCAL, int(port), timeout=1.5)
        conn.request('POST', '/'+action, json.dumps(data).encode(),
                     {'Authorization': 'Bearer '+token, 'Content-Type': 'application/json'})
        response = conn.getresponse()
        if response.status != 200:
            raise OSError()
        return json.loads(response.read(2097153))
    except (HTTPException,OSError,ValueError,TypeError) as exc:
        failed('control.unavailable',exc)
        raise Unavailable('Playback service unavailable. Restart Kodi.') from exc
    finally:
        if conn:
            conn.close()


class Room:
    """Stable source and playback state. Each window gets a fresh ticket."""
    def __init__(self,index,rows,source=None):
        self.source=source
        self.rows=rows
        self.index=index
        self.ticket=secrets.token_hex(12)
        self.window=self.ticket
        self.attached=False
        self.selected=None
        self.commands=queue.Queue()
        self.seen=time.monotonic()
        self.claimed=False
        self.closed=False
        self.snapshot=None


class Control:
    def __init__(self):
        self.lock=threading.Lock()
        self.room=None
        self.pending=None
        self.albums={}
        self.sources={}
        self.closed=False

    def stop(self):
        with self.lock:
            if self.room:
                self.room.closed=True

    def dispatch(self,action,data):
        with self.lock:
            if self.closed:
                return None
            r=self.room
            if action=='busy':
                return bool(r or self.pending)
            if action=='return_player':
                if (not r or r.closed or r.window or self.pending or
                        not r.snapshot or r.snapshot['status']=='idle'):
                    return None
                r.window=secrets.token_hex(12)
                r.seen=time.monotonic()
                return r.window
            if action=='open':
                source=self.sources.get(data.get('slot'))
                rows=source.rows if source else data.get('rows',[])
                index=data['index']
                if self.pending or (r and r.window) or not 0<=index<len(rows) or (source and rows[index][0]!=data['key']):
                    return None
                self.pending=Room(index,rows,source)
                return self.pending.window
            if action=='stop':
                self.pending=None
                if r:
                    r.closed=True
                return True
            if action in ('prepare','attach','poll','command','leave','slice'):
                token=data.get('ticket')
                if self.pending and self.pending.window==token:
                    r=self.pending
                if not token or not r or r.window!=token or r.closed:
                    return None
                if action=='attach':
                    if r.attached or not r.snapshot:return None
                    if r is self.pending:
                        # Commit a new source only after its window has opened.
                        self.room=r
                        self.pending=None
                    r.attached=r.claimed=True
                    r.seen=time.monotonic()
                    return True
                if action=='leave':
                    if r is self.pending:
                        self.pending=None
                    else:
                        r.selected=data.get('selected') or r.selected
                        r.window=None
                        r.attached=False
                    return True
                if action=='prepare':
                    if r.attached:return None
                    if not r.claimed:
                        from direct import Player
                        preview=Player(r,None).snapshot()
                        preview.update(status='buffering',revision=0)
                        r.snapshot=preview
                elif not r.attached and action!='slice':return None
                if action=='slice':
                    r.seen=time.monotonic()
                    if not r.snapshot or r.snapshot['revision']!=data['revision']:return None
                    start=data['start']
                    return r.snapshot['queue'][start:start+500]
                r.seen=time.monotonic()
                if action in ('poll','prepare'):
                    snap=r.snapshot
                    if not snap:return {}
                    result=dict(snap,selected=r.selected)
                    rows=result.pop('queue')
                    if data.get('revision')!=snap['revision']:
                        result['queue']=rows[:500]
                        result['count']=len(rows)
                    return result
                cmd=data['cmd']
                if cmd not in ('play_pause','stop','previous','next','shuffle','repeat','play_item'):
                    raise ValueError()
                r.commands.put((cmd,data.get('key')))
                return True
            if action=='register':
                from sources import Source
                src=Source(data['kind'],data['params'],data['entries'],data['nxt'])
                self.sources[src.slot]=src
                while len(self.sources)>12:
                    victim=next(k for k,v in self.sources.items() if not r or v is not r.source)
                    self.sources.pop(victim)
                return src.slot
            if action=='refresh':
                for src in reversed(self.sources.values()):
                    if (src.refresh_until>time.monotonic() and src.kind==data['kind']
                            and src.params==data['params']):
                        src.refresh_until=0
                        src.shown=len(src.entries)
                        return [src.slot,src.shown]
                return None
            if action=='entries':
                src=self.sources[data['slot']]
                start=data['start']
                return src.entries[start:min(src.shown,start+100)]
            if action=='store':
                for key,value in data.get('albums',{}).items():
                    self.albums[key]=value
                while len(self.albums)>512:
                    self.albums.pop(next(iter(self.albums)))
                return True
            if action=='album':
                return self.albums.get(data['key'],{})
            raise ValueError()


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def do_POST(self):
        try:
            if (self.headers.get('Host') != '%s:%d'%(LOCAL,self.server.server_port)
                    or not secrets.compare_digest(self.headers.get('Authorization',''),
                                                  'Bearer '+self.server.token)):
                self.send_error(403)
                return
            size=int(self.headers.get('Content-Length','0'))
            if not 0<size<=2097152:
                self.send_error(413)
                return
            data=json.loads(self.rfile.read(size))
            if not isinstance(data,dict):
                raise ValueError()
            result=self.server.control.dispatch(self.path[1:],data)
            body=json.dumps(result).encode()
            self.send_response(200)
            self.send_header('Content-Type','application/json')
            self.send_header('Cache-Control','no-store')
            self.send_header('Content-Length',str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (ValueError,TypeError,KeyError,IndexError,AttributeError):
            self.send_error(400)
        except OSError:
            pass


class Server(ThreadingHTTPServer):
    daemon_threads=True
    block_on_close=False
    def __init__(self):
        self.control=Control()
        self.token=secrets.token_hex(32)
        super().__init__((LOCAL,0),Handler)

    def get_request(self):
        sock,addr=super().get_request()
        sock.settimeout(2)
        return sock,addr

    def start(self):
        self.worker=threading.Thread(target=self.serve_forever,args=(.1,),daemon=True)
        self.worker.start()
        save(ENDPOINT,json.dumps([self.server_port,self.token]).encode())
        event('control.ready')

    def close(self):
        with self.control.lock:
            self.control.closed=True
        self.control.stop()
        self.shutdown()
        self.server_close()
        self.worker.join(.3)
