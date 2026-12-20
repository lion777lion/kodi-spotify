"""PCM diagnostics for 48 kHz stereo signed 16-bit streams."""
import math
import time
from lionlog import event

class Levels:
    """Meter the primary outgoing PCM stream. Samples pass through unchanged."""
    def __init__(self,index,resume=False,label=None):
        self.started=time.monotonic()
        self.resume=resume
        self.label=label or ('resume.level' if resume else 'pcm.level')
        self.index=index
        self.samples=self.power=self.peak=self.clipped=self.windows=0

    def add(self,data,block=0,held=False):
        samples=memoryview(data).cast('h')
        if not samples:
            return
        self.peak=max(self.peak,max(samples),-min(samples))
        self.power+=sum(v*v for v in samples)
        self.samples+=len(samples)
        if self.peak>=32767:
            self.clipped+=sum(v in (-32768,32767) for v in samples)
        if self.samples>=(9600 if self.resume else 96000):
            self.windows+=1
            if self.resume or self.windows<=5 or self.windows%10==0 or self.clipped:
                def db(x):
                    return round(20*math.log10(x/32768),1) if x else 'silence'
                event(self.label,index=self.index,
                      elapsed_ms=self.windows*(100 if self.resume else 1000),
                      block=block,held=held,peak_dbfs=db(self.peak),
                      rms_dbfs=db(math.sqrt(self.power/self.samples)),full_scale=self.clipped)
            self.samples=self.power=self.peak=self.clipped=0

