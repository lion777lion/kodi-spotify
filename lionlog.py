"""Diagnostic events only. Never log argv, exception messages, URLs or response bodies."""
import os
import re
import secrets
import threading
import time
import xbmc
import xbmcaddon
import xbmcvfs

from options import flag
VERBOSE=flag('logging')
VERSION='0.4.1'
BASE=xbmcvfs.translatePath(xbmcaddon.Addon('plugin.audio.lionstream').getAddonInfo('profile'))
PATH=os.path.join(BASE,'lionstream.log')
RUN=secrets.token_hex(3)
owner=threading.get_ident()
lock=threading.Lock()

def start_session():
    """Only the persistent service owns the log's lifetime."""
    try:
        with lock:
            os.makedirs(BASE,exist_ok=True)
            with open(PATH,'wb'):
                pass
    except OSError as exc:
        failed('log.reset_failed',exc)

def elapsed(start):
    return int(1000*(time.monotonic()-start))

def event(name,**fields):
    if not VERBOSE and not any(tag in name for tag in ("error","failure","abort","failed","timeout","stall")):
        return
    try:
        # Only constants and numeric fields are supplied by callers.
        def clean(v):
            if isinstance(v,(int,float,bool)) or v is None:
                return str(v)
            return v if isinstance(v,str) and re.fullmatch('[a-zA-Z0-9._/-]{1,60}',v) and not re.search('[a-zA-Z0-9]{22,}',v) else 'omitted'
        msg='[LionStream %s %s] %s '%(VERSION,RUN,name)+' '.join(k+'='+clean(v) for k,v in fields.items())
        now=time.time()
        line='%s.%03d %s\n'%(time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now)),int(now*1000)%1000,msg)
        try:
            with lock:
                if os.path.isfile(PATH) and os.path.getsize(PATH)>2097152:
                    try:
                        os.replace(PATH,PATH+'.1')
                    except OSError:
                        pass
                with open(PATH,'ab') as out:
                    out.write(line.encode('utf-8'))
        except OSError:
            pass
        if threading.get_ident()==owner:
            xbmc.log(msg,xbmc.LOGINFO)
    except Exception:
        pass

def failed(name,exc):
    tb=exc.__traceback__
    while tb and tb.tb_next:
        tb=tb.tb_next
    event(name,error=type(exc).__name__,module=os.path.basename(tb.tb_frame.f_code.co_filename) if tb else None,
          line=tb.tb_lineno if tb else 0,errno=getattr(exc,'errno',None),winerror=getattr(exc,'winerror',None))

class Watch:
    def __init__(self):
        self.tick=time.monotonic()
        self.phase='init'
        self.done=threading.Event()
        self.worker=threading.Thread(target=self.run,daemon=True)
        self.worker.start()
    def mark(self,phase):
        self.phase=phase
        self.tick=time.monotonic()
    def call(self,phase,fn,*args):
        self.mark(phase)
        start=time.monotonic()
        event('kodi.enter',phase=phase)
        try:
            return fn(*args)
        finally:
            self.mark('service.poll')
            event('kodi.exit',phase=phase,elapsed_ms=elapsed(start))

    def run(self):
        next_report=0
        while not self.done.wait(.5):
            if elapsed(self.tick)>2000 and time.monotonic()>=next_report:
                event('service.stall',phase=self.phase,wait_ms=elapsed(self.tick))
                next_report=time.monotonic()+5
    def close(self):
        self.done.set()
