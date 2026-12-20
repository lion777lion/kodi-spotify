"""64 bytes of control data shared with the in-process Lion PCM decoder.
Only the decoder accesses audio samples. Each DWORD has one writer.
"""
import mmap
import os
import secrets
import time
from lionlog import event
from shared import ROOT

SESSION, SERIAL, READER, ALLOW, END, SIGNAL, COUNT, FAILED, HOLD, EPOCH = range(10)


def slot_path(i):
    return os.path.join(ROOT, 'pcm', 'lionstream-%02d.lionpcm' % i)


class Native:
    def __init__(self, count):
        self.urls=[slot_path(i) for i in range(count)]
        os.makedirs(os.path.dirname(self.urls[0]),exist_ok=True)
        for path in self.urls:
            try:
                with open(path,'xb') as f:
                    f.write(b'Lion PCM v3\n')
            except FileExistsError:
                pass
        self.mem=mmap.mmap(-1,64,tagname='Local\\LionPCM3_%d'%os.getpid())
        self.words=memoryview(self.mem).cast('I')
        self.words[SESSION]=0
        for i in range(1,16):
            self.words[i]=0
        self.words[COUNT]=count
        self.words[SESSION]=secrets.randbelow(0x7ffffffe)+1
        self.token=0
        self.paused=True

    @property
    def sequence(self):
        return time.monotonic_ns()//1000000

    @property
    def signal(self):
        return bool(self.token and self.words[SIGNAL]==self.token)

    @property
    def failure(self):
        token=self.words[FAILED]
        return 'Capture failed. Check CABLE Output and kodi.log.' if token and token in (self.token,self.words[READER]) else None

    def reader(self):
        token=self.words[READER]
        if token and token!=self.words[END] and 1<=token%256<=len(self.urls):
            return token
        return 0

    def select(self,token):
        self.token=token
        self.paused=True
        self.words[ALLOW]=0
        self.words[HOLD]=0
        event('native.open',index=(token%256)-1,serial=token>>8)

    def hold(self):
        self.paused=True
        self.words[HOLD]=self.token
        self.words[ALLOW]=0

    def release(self):
        self.words[EPOCH]+=1
        self.words[ALLOW]=self.token
        self.words[HOLD]=0
        self.paused=False

    def finish(self):
        self.words[END]=self.token
        self.words[ALLOW]=0
        event('native.eof',serial=self.token>>8)

    def close(self):
        self.words[SESSION]=0
        self.words.release()
        self.mem.close()
