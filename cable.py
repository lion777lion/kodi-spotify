"""WinMM recording from the named virtual cable only. No fallback device."""
import ctypes as c
import struct
import time

U, W, P = c.c_uint32, c.c_uint16, c.c_void_p
RATE = 48000
BLOCK = 9600

class Caps(c.Structure):
    _fields_ = [('mid',W),('pid',W),('version',U),('name',c.c_wchar*32),
                ('formats',U),('channels',W),('reserved',W)]

class Header(c.Structure):
    _fields_ = [('data',P),('size',U),('used',U),('user',P),('flags',U),
                ('loops',U),('next',P),('reserved',P)]

def device():
    api = c.windll.winmm
    for i in range(api.waveInGetNumDevs()):
        caps = Caps()
        if not api.waveInGetDevCapsW(c.c_size_t(i), c.byref(caps), c.sizeof(caps)):
            name = caps.name.lower()
            if "cable output" in name and "vb-audio" in name:
                return i, caps.name
    raise LookupError()

def wav():
    return struct.pack('<4sI4s4sIHHIIHH4sI', b'RIFF',0xffffffff,b'WAVE',b'fmt ',16,
                       1,2,RATE,RATE*4,4,16,b'data',0xffffffff)

def live_packets(pcm):
    """Short RIFF data chunks keep the WAV demuxer's initial packet scan bounded."""
    if len(pcm)%4:
        raise ValueError('Unaligned stereo PCM')
    return b''.join(struct.pack('<4sI',b'data',len(chunk))+chunk
                    for chunk in (pcm[i:i+1920] for i in range(0,len(pcm),1920)))

def check(result):
    if result:
        raise OSError(result, 'WinMM')

def capture(done):
    api = c.windll.winmm
    fmt = c.create_string_buffer(struct.pack('<HHIIHHH',1,2,RATE,RATE*4,4,16,0))
    h = P()
    check(api.waveInOpen(c.byref(h),device()[0],fmt,0,0,0))
    buffers = []
    size = c.sizeof(Header)
    try:
        for i in range(20):
            buf = c.create_string_buffer(BLOCK)
            head = Header(c.addressof(buf),BLOCK)
            check(api.waveInPrepareHeader(h,c.byref(head),size))
            buffers.append((head,buf))
            check(api.waveInAddBuffer(h,c.byref(head),size))
        check(api.waveInStart(h))
        i = 0
        while not done.is_set():
            head, buf = buffers[i]
            if not head.flags & 1:
                time.sleep(.005)
                continue
            data = buf.raw[:head.used]
            head.used = 0
            check(api.waveInAddBuffer(h,c.byref(head),size))
            i = (i+1) % len(buffers)
            if data:
                yield data
    finally:
        api.waveInReset(h)
        for head, buf in buffers:
            api.waveInUnprepareHeader(h,c.byref(head),size)
        api.waveInClose(h)
