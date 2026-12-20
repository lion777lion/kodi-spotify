import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from cable import wav, capture

class Stream(BaseHTTPRequestHandler):
    def log_message(self, *args):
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

    def do_GET(self):
        if not self.do_HEAD():
            return
        s = self.server
        self.connection.settimeout(3)
        try:
            self.wfile.write(wav())
            with s.lock:
                if s.done.is_set():
                    return
                blocks = capture(s.done)
                try:
                    for data in blocks:
                        self.wfile.write(data)
                        s.last = time.monotonic()
                        if not s.signal and any(abs(x)>32 for x in memoryview(data).cast('h')):
                            s.signal = True
                finally:
                    blocks.close()
        except (ConnectionError, TimeoutError):
            pass
        except Exception as exc:
            s.failure = type(exc).__name__

class Bridge(ThreadingHTTPServer):
    daemon_threads = False
    def __init__(self, handler=Stream, count=1):
        self.done = threading.Event()
        self.lock = threading.Lock()
        self.path = '/'+secrets.token_urlsafe(24)+'.wav'
        self.signal = False
        self.failure = None
        self.last = 0
        super().__init__(('127.0.0.1',0), handler)
        self.url = 'http://127.0.0.1:%s%s' % (self.server_port,self.path)
        self.paths = [self.path] if handler is Stream else [self.path[:-4]+"/%d.wav"%i for i in range(count)]
        self.urls = ["http://127.0.0.1:%s%s"%(self.server_port,p) for p in self.paths]
        self.ready = self.active = None
        self.thread = threading.Thread(target=self.serve_forever,args=(.1,))
        self.thread.start()

    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(4)
        return sock, addr

    def close(self):
        self.done.set()
        self.shutdown()
        self.thread.join()
        self.server_close()
