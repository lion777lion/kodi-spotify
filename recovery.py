"""Last resort for the Windows PAPlayer close path. Never post a player action."""
import ctypes as c
import os
import threading
from lionlog import event, failed


def kodi_window():
    user = c.WinDLL('user32', use_last_error=True)
    pointer = c.c_void_p
    user.FindWindowExW.restype = pointer
    user.FindWindowExW.argtypes = [pointer, pointer, c.c_wchar_p, c.c_wchar_p]
    user.SendMessageTimeoutW.restype = c.c_ssize_t
    user.SendMessageTimeoutW.argtypes = [pointer,c.c_uint,c.c_size_t,c.c_ssize_t,
                                         c.c_uint,c.c_uint,c.POINTER(c.c_size_t)]
    hwnd = None
    while True:
        hwnd = user.FindWindowExW(None, hwnd, 'Kodi', None)
        if not hwnd:
            return None
        pid = c.c_uint32()
        user.GetWindowThreadProcessId(pointer(hwnd), c.byref(pid))
        if pid.value == os.getpid() and user.IsWindowVisible(pointer(hwnd)):
            break

    def ping():
        pid = c.c_uint32()
        user.GetWindowThreadProcessId(pointer(hwnd), c.byref(pid))
        if pid.value != os.getpid() or not user.IsWindowVisible(pointer(hwnd)):
            return None
        result = c.c_size_t()
        c.set_last_error(0)
        if user.SendMessageTimeoutW(hwnd, 0, 0, 0, 3, 1000, c.byref(result)):
            return True
        return False if c.get_last_error() in (0,1460) else None
    return ping


class Recovery:
    def __init__(self, stream, enabled):
        self.stream = stream
        self.failed = threading.Event()
        self.misses = 0
        self.worker = None
        if enabled and os.name == 'nt':
            self.worker = threading.Thread(target=self.run,daemon=True)
            self.worker.start()

    def check(self, ping):
        s = self.stream
        path = s.active
        if not path or s.ready!=path or not s.av_ready or s.ended==path:
            self.misses=0
            return
        response = ping()
        if response is not False or s.active!=path or s.done.is_set() or s.ended==path:
            self.misses=0
            return
        self.misses+=1
        event('recovery.timeout',count=self.misses)
        if self.misses>=3:
            with s.cv:
                if s.active==path and s.ready==path and s.ended!=path and not s.done.is_set():
                    self.failed.set()
                    s.finish()
                    event('recovery.eof')

    def run(self):
        try:
            ping = kodi_window()
            event('recovery.window',found=bool(ping))
            if ping:
                while not self.stream.done.wait(1) and not self.failed.is_set():
                    self.check(ping)
        except Exception as exc:
            failed('recovery.unavailable',exc)
