"""WinMM detection from the named virtual cable only. No fallback device."""
import ctypes as c

U, W, P = c.c_uint32, c.c_uint16, c.c_void_p

class Caps(c.Structure):
    _fields_ = [('mid',W),('pid',W),('version',U),('name',c.c_wchar*32),
                ('formats',U),('channels',W),('reserved',W)]

def device():
    api = c.windll.winmm
    for i in range(api.waveInGetNumDevs()):
        caps = Caps()
        if not api.waveInGetDevCapsW(c.c_size_t(i), c.byref(caps), c.sizeof(caps)):
            name = caps.name.lower()
            if "cable output" in name and "vb-audio" in name:
                return i, caps.name
    raise LookupError()

