"""Authenticated loopback control. HTTP workers never call the Kodi player."""
import json
import secrets
import threading
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from shared import read, save
from lionlog import event, failed

ENDPOINT = 'control034.json'
LOCAL = '127.0.0.1'


class Unavailable(Exception):
    pass


def call(action, **data):
    conn = None
    try:
        port, token = json.loads(read(ENDPOINT))
        conn = HTTPConnection(LOCAL, int(port), timeout=11 if action=='resolve' else 1.5)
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


class Request:
    def __init__(self,index,rows):
        self.index, self.rows = index, rows
        self.ids = [row[0] for row in rows]
        self.token = secrets.token_hex(6)
        self.ready = threading.Event()
        self.cancel = threading.Event()
        self.urls = None
        self.selection = (None, None, False)
        self.error = None

    def publish(self,urls):
        self.urls = urls
        self.ready.set()

    def reject(self,message):
        self.error = message
        self.ready.set()

    def interrupt(self):
        self.cancel.set()
        self.ready.set()


class Control:
    def __init__(self):
        self.lock = threading.Lock()
        self.current = self.pending = None
        self.pages, self.albums = {}, {}
        self.closed = False

    def take(self):
        with self.lock:
            if self.pending is None:
                return None
            self.current, self.pending = self.pending, None
            return self.current

    def done(self,req):
        with self.lock:
            if self.current is req:
                self.current = None
            if not req.ready.is_set():
                req.interrupt()

    def stop(self):
        with self.lock:
            if self.current:
                self.current.interrupt()
            if self.pending:
                self.pending.interrupt()
                self.pending = None

    def dispatch(self,action,data):
        if action=='stop':
            self.stop()
            return True
        with self.lock:
            if self.closed:
                return None
            if action=='busy':
                return bool(self.current or self.pending)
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
            if action=='resolved':
                req=self.current
                if not req or req.cancel.is_set():
                    return False
                target,ticket,confirmed=req.selection
                if not ticket or ticket!=data.get('ticket') or confirmed:
                    return False
                req.selection=(target,ticket,True)
                return True
            if action!='resolve':
                raise ValueError()
            rows,index=data['rows'],data['index']
            if not 0<=index<len(rows)<=50:
                raise ValueError()
            ids=[row[0] for row in rows]
            req=self.pending or self.current
            reuse=bool(req and not req.cancel.is_set() and req.ids==ids and req.urls)
            ticket=None
            if reuse:
                # A resolver can be called for a probe. Never start audio here.
                ticket=secrets.token_hex(8)
                req.selection=(index,ticket,False)
            else:
                for old in (self.pending,self.current):
                    if old:
                        old.interrupt()
                req=self.pending=Request(index,rows)
        # Never hold the routing lock while the main service starts Soloist.
        if not req.ready.wait(9.8):
            req.interrupt()
            return {'error':'No response from the playback service.'}
        if req.cancel.is_set():
            return {}
        if req.error:
            return {'error':req.error}
        return {'path':req.urls[index], 'reuse':reuse,'ticket':ticket}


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
