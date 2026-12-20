"""Reattach only to the configured executable listening on the profile port."""
import ctypes as c
import os
import socket
import struct
from lionlog import event


def owns_listener(pid, port):
    table = c.WinDLL('iphlpapi').GetExtendedTcpTable
    size = c.c_uint32()
    if table(None, c.byref(size), 0, socket.AF_INET, 3, 0) != 122:
        return False
    data = c.create_string_buffer(size.value)
    if table(data, c.byref(size), 0, socket.AF_INET, 3, 0):
        return False
    count, = struct.unpack_from('<I', data)
    for i in range(count):
        _, addr, local, _, _, owner = struct.unpack_from('<6I', data, 4+i*24)
        if owner == pid and addr == 0x0100007f and socket.ntohs(local & 65535) == port:
            return True
    return False


class Existing:
    reused = True

    def __init__(self, kernel, handle, pid, port):
        self.kernel, self.handle = kernel, handle
        self.pid, self.port = pid, port

    def poll(self):
        return None if self.kernel.WaitForSingleObject(self.handle, 0) == 258 else 1

    def close(self):
        self.kernel.CloseHandle(self.handle)
        event('soloist.detached', pid=self.pid)


def existing(exe, read):
    if os.name != 'nt':
        return
    try:
        pid = int(read('data/soloist.pid'))
        port = int(read('data/ws.port'))
        if not (0 < pid < 2**32 and 0 < port < 65536):
            return
        kernel = c.WinDLL('kernel32')
        kernel.OpenProcess.restype = c.c_void_p
        handle = c.c_void_p(kernel.OpenProcess(0x101000, 0, c.c_uint32(pid)))
        if not handle:
            return
        try:
            path = c.create_unicode_buffer(32768)
            size = c.c_uint32(len(path))
            if (kernel.QueryFullProcessImageNameW(handle, 0, path, c.byref(size))
                    and os.path.samefile(exe, path.value) and owns_listener(pid, port)):
                event('soloist.reuse', pid=pid)
                proc = Existing(kernel, handle, pid, port)
                handle = None
                return proc
        finally:
            if handle:
                kernel.CloseHandle(handle)
    except (OSError, ValueError, struct.error):
        return
