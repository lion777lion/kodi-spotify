"""Restrict Soloist output to diagnostic vocabulary and labelled error codes."""
import re
from lionlog import event, failed

# Free text may contain secrets even without a recognisable prefix. Retain
# diagnostic terms in order, never raw arguments, URLs, paths or identities.
WORDS=set("""
a abort aborted access acquire activate active address after again allowed already
another api api-key application argument arguments at attempt audio audio-device
authentication authorization backend bad be bind blocked build busy by cache cache-dir
cache-size cannot caused certificate changed channel channels client closed code command
command-line concurrent config configuration connect connected connecting connection
context corrupt corrupted could create credential credentials current data data-dir
database decode decrypt default denied details device device-name devices directory
disabled disk dns driver during enabled encryption endpoint error exception exclusive
executable exists exit expired failed failure fatal file find flag for format found from
full general get handshake has held host id in incompatible init initial initial-volume
initialization initialize initializing input instance invalid invalidated is key left
library limit listen load loading local lock locked log login long machine malformed
many maximum may memory minimum missing mutex name network newer no not number obtain
occupied of on one only open opened operation option options or os other out outdated
output owner pair paired pairing panic parameter parse path permission pid please port
previous process profile protected protocol quota range rate read read-only refused
rejected removed required requires reset resolution resource response restricted
retrieval revoked run running runtime sample saved server service session setup shared
sharing short signed single-track socket soloist space specified spotify stale start
started starting startup status storage stored stream supported syntax system the this
thread time timed timeout tls to token too try unable unauthorized unavailable
unexpected unknown unrecognized unsupported update usage use used using valid value
verbose version violation volume alsa pulse pulseaudio pipewire sink hdmi output websocket while linux with writable
write ws
""".split())
FLAGS={'-i','-k','-n','-d','-w','-z','-c','-s','-p','-v'}
ANSI=re.compile(r'\x1b\[[0-9;]*[a-zA-Z]')
SENSITIVE=re.compile(r'(?:[a-z]+://|spotify:|[a-z]:[\\/]|[\\/]|\S+@)\S*',re.I)
CODE=re.compile(r'\b(?:os error|win32|errno|hresult|error code|status|http|code|error)\s*[:=]?\s*(0x[0-9a-f]{1,8}|[0-9]{1,10})\b')
TOKEN=re.compile(r'(?<![a-z0-9_])(?:--?)?[a-z][a-z0-9-]*(?![a-z0-9_])')

def safe_message(line,key):
    if key:
        line=line.replace(key,' ')
    line=SENSITIVE.sub(' ',ANSI.sub('',line)).lower()
    code=CODE.search(line)
    terms=[]
    for token in TOKEN.findall(line):
        if token in FLAGS or token.lstrip('-') in WORDS:
            terms.append(token)
    value=code.group(1) if code else None
    if not value:
        hr=re.search(r'\b0x[0-9a-f]{8}\b',line)
        value=hr.group() if hr else None
    return ' '.join(terms)[:180],value

def diagnostics(pipe,key=''):
    seen=set()
    try:
        with pipe:
            while True:
                raw=pipe.readline(4096)
                if not raw:
                    break
                msg,code=safe_message(raw.decode('utf-8','replace'),key)
                if not msg and not code:
                    continue
                important=bool(code or re.search(r'\b(error|fatal|panic|failed|usage|denied|invalid|unable|exception|unknown|expired|caused)\b',msg))
                if (msg,code) in seen or len(seen)>=(160 if important else 36):
                    continue
                seen.add((msg,code))
                terms=msg.replace(' ','_')
                fields={'part%d'%(i//60+1):terms[i:i+60] for i in range(0,len(terms),60)}
                event('soloist.diag',code=code,**fields)
    except OSError as exc:
        failed('soloist.diagnostic_error',exc)
