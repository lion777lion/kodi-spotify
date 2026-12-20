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

ENDPOINT = 'control041.json'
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
    """One UI lease. No playback until a window has subscribed."""
    def __init__(self,index,rows):
        self.rows=rows
        self.index=index
        self.ticket=secrets.token_hex(12)
        self.commands=queue.Queue()
        self.seen=time.monotonic()
        self.claimed=False
        self.closed=False
        self.snapshot=None


class Control:
    def __init__(self):
        self.lock=threading.Lock()
        self.room=None
        self.pages,self.albums={},{}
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
                return bool(r)
            if action=='open':
                rows,index=data['rows'],data['index']
                if r or not 0<=index<len(rows)<=50:
                    return None
                self.room=Room(index,rows)
                return self.room.ticket
            if action=='stop':
                if r:
                    r.closed=True
                return True
            if action in ('attach','poll','command','leave'):
                if not r or r.ticket!=data.get('ticket') or r.closed:
                    return None
                if action=='attach':
                    if r.claimed:return None
                    r.claimed=True
                    r.seen=time.monotonic()
                    return True
                if action=='leave':
                    r.closed=True
                    return True
                if not r.claimed:return None
                r.seen=time.monotonic()
                if action=='poll':
                    return r.snapshot or {}
                cmd=data['cmd']
                if cmd not in ('play_pause','stop','previous','next','shuffle','repeat','play_item'):
                    raise ValueError()
                r.commands.put((cmd,data.get('key')))
                return True
            if action=='store':
                for key,value in data.get('albums',{}).items():
                    self.albums[key]=value
                while len(self.albums)>512:
                    self.albums.pop(next(iter(self.albums)))
                if not data.get('rows'):
                    return ''
                slot=secrets.token_hex(8)
                self.pages[slot]=data['rows']
                if len(self.pages)>32:
                    self.pages.pop(next(iter(self.pages)))
                return slot
            if action=='page':
                return self.pages.get(data['slot'],[])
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
