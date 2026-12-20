"""Private ARM64 runtime. No changes to the LibreELEC system partition."""
import hashlib
import io
import os
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path
import fcntl
import xbmc
from lionlog import event, failed
from options import setting

BASE = Path('/storage/.local/share/plugin.audio.lionstream')
BASE.mkdir(mode=0o700, parents=True, exist_ok=True)
BASE.chmod(0o700)
DOWNLOADS = Path('/storage/downloads')
URL = 'https://soloist-builds.spotifycdn.com/soloist_release_arm64.tar.gz'
BIN = BASE / 'bin'
EXE = BIN / 'soloist'
DATA = BASE / 'data'
SINK = 'lionstream_pi5'


def lock():
    handle = (BASE / 'session.lock').open('ab')
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise RuntimeError('Lion Stream is busy. Stop playback or pairing first.')
    return handle


def environment(directory=BIN):
    return dict(os.environ, LD_LIBRARY_PATH=os.pathsep.join(filter(None, (
        str(directory), os.environ.get('LD_LIBRARY_PATH')))), LC_ALL='C')


def version(binary):
    proc = subprocess.run([str(binary), '--version'], env=environment(binary.parent),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=8)
    text = proc.stdout.decode(errors='replace')
    stamp = re.search(r'build (\d{10})', text)
    if proc.returncode or not stamp:
        missing = re.search(r'(lib[\w.+-]+\.so[.\d]*): cannot open', text)
        raise RuntimeError('Soloist check failed: ' + (missing[1] if missing else 'unsupported build'))
    return int(stamp[1])

DEB = 'libatomic1_14.2.0-19_arm64.deb'
DIGEST = '7ccff90234484bf21ae5ecb79d25b6a84b2f4038f65dd139085b2e3a937cd8dc'


def atomic_library(temp):
    # Only accept the exact package published by Debian for trixie/arm64.
    raw = None
    local = DOWNLOADS / DEB
    if local.is_file() and local.stat().st_size == 10128:
        candidate = local.read_bytes()
        if hashlib.sha256(candidate).hexdigest() == DIGEST:
            raw = candidate
    if not raw:
        for host in ('deb.debian.org', 'ftp.debian.org'):
            try:
                url = 'https://' + host + '/debian/pool/main/g/gcc-14/' + DEB
                with urllib.request.urlopen(url, timeout=12) as res:
                    candidate = res.read(10129)
                if hashlib.sha256(candidate).hexdigest() != DIGEST:
                    raise ValueError('Package SHA256 mismatch')
                raw = candidate
                break
            except (OSError, ValueError) as exc:
                failed('libatomic.download_error',exc)
    if not raw:
        raise RuntimeError('Cannot fetch verified ' + DEB)
    offset = 8
    while offset + 60 <= len(raw):
        header = raw[offset:offset+60]
        size = int(header[48:58])
        offset += 60
        if header.startswith(b'data.tar.xz'):
            packed = raw[offset:offset+size]
            break
        offset += size + size % 2
    else:
        raise ValueError('Missing Debian archive data')
    try:
        import lzma
        data = lzma.decompress(packed)
    except ImportError:
        cmd = ['xz', '-dc'] if shutil.which('xz') else ['busybox', 'xzcat']
        data = subprocess.run(cmd, input=packed, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=5, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:') as tar:
        member = tar.getmember('./usr/lib/aarch64-linux-gnu/libatomic.so.1.2.0')
        lib = tar.extractfile(member).read()
    if lib[:6] != bytes.fromhex('7f454c460201') or lib[18:20] != bytes.fromhex('b700'):
        raise ValueError('Not ARM64 libatomic')
    (Path(temp) / 'libatomic.so.1').write_bytes(lib)


def install(monitor):
    if platform.machine() not in ('aarch64', 'arm64'):
        raise RuntimeError('This build requires LibreELEC ARM64.')
    BIN.mkdir(mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=str(BASE)) as temp:
        binary = Path(temp) / 'soloist'
        archive = Path(temp) / 'download.tar.gz'
        with urllib.request.urlopen(URL, timeout=12) as src, archive.open('wb') as dst:
            if not src.geturl().startswith('https://soloist-builds.spotifycdn.com/'):
                raise ValueError('Unexpected download destination')
            start = time.monotonic()
            while True:
                if monitor.abortRequested() or time.monotonic() - start > 100:
                    raise RuntimeError('Download cancelled or timed out')
                chunk = src.read(262144)
                if not chunk:
                    break
                if dst.tell() + len(chunk) > 128 * 1024**2:
                    raise ValueError('Archive size limit')
                dst.write(chunk)
        with tarfile.open(archive, 'r:gz') as tar:
            for entry in tar:
                if entry.isfile() and Path(entry.name).name == 'soloist':
                    if not 64 <= entry.size <= 256 * 1024**2:
                        raise ValueError('Unexpected binary size')
                    with tar.extractfile(entry) as src, binary.open('wb') as dst:
                        shutil.copyfileobj(src, dst)
                    break
            else:
                raise ValueError('Soloist executable missing')
        with binary.open('rb') as f:
            header = f.read(20)
        if header[:6] != b'\x7fELF\x02\x01' or header[18:20] != b'\xb7\x00':
            raise ValueError('Expected ARM64 ELF')
        binary.chmod(0o700)
        atomic_library(temp)
        stamp = version(binary)
        if time.time() >= stamp + 90 * 86400:
            raise RuntimeError('Soloist download expired. Check system time.')
        with lock():
            if EXE.exists():
                try:
                    current = version(EXE)
                except (OSError, RuntimeError, subprocess.SubprocessError):
                    current = 0
                if current > stamp:
                    return
                if current and current < stamp:
                    shutil.copyfile(EXE, BIN / 'previous.tmp')
                    (BIN / 'previous.tmp').chmod(0o700)
                    os.replace(BIN / 'previous.tmp', BIN / 'previous')
            os.replace(Path(temp) / 'libatomic.so.1', BIN / 'libatomic.so.1')
            os.replace(binary, EXE)
            (BIN / 'build').write_text(str(stamp))
            event('runtime.installed', build=stamp)


def configure(key):
    with lock():
        DATA.mkdir(mode=0o700, exist_ok=True)
        p = subprocess.run([str(EXE), 'setup-api-key', '--data-dir', str(DATA)],
            input=(key+'\n').encode(), env=environment(), stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=12)
        if p.returncode:
            raise RuntimeError('Soloist could not save the key.')
        (BASE / 'configured').touch(mode=0o600)


def maintenance(monitor):
    if not EXE.exists():
        return
    try:
        stamp = int((BIN / 'build').read_text())
        if time.time() >= stamp + 76 * 86400 and not monitor.abortRequested():
            install(monitor)
    except Exception as exc:
        failed('runtime.update_failed', exc)


def pactl(*args):
    p = subprocess.run(['pactl', *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=3, env=dict(os.environ, LC_ALL='C'))
    if p.returncode:
        event('pulse.error', action=args[0], code=p.returncode)
        raise RuntimeError('PulseAudio failed: ' + args[0] + '. Check HDMI and stop other playback.')
    return p.stdout.decode(errors='replace').strip()


def cleanup_sink():
    for line in pactl('list','short','modules').splitlines():
        bits = line.split()
        if len(bits)>2 and bits[0].isdigit() and bits[1]=='module-alsa-sink' and 'sink_name='+SINK in bits:
            pactl('unload-module',bits[0])


class Audio:
    def __init__(self):
        self.module = None
        self.suspended = False

    def open(self):
        card = setting('hdmi_card').strip() or 'vc4hdmi0'
        if card not in ('vc4hdmi0', 'vc4hdmi1'):
            raise RuntimeError('Select vc4hdmi0 or vc4hdmi1 in Playback settings.')
        if xbmc.Player().isPlaying():
            raise RuntimeError('Stop Kodi playback first.')
        self.suspended = True
        if xbmc.audioSuspend() is False:
            raise RuntimeError('Kodi could not release HDMI.')
        if xbmc.Monitor().waitForAbort(.65) or xbmc.Player().isPlaying():
            raise RuntimeError('HDMI handoff cancelled.')
        cleanup_sink()
        result = pactl('load-module','module-alsa-sink','device=hdmi:CARD='+card+',DEV=0',
                       'sink_name='+SINK,'rate=48000','channels=2','tsched=0')
        if not result.isdigit():
            raise RuntimeError('Unable to verify HDMI module.')
        self.module = result
        event('pulse.open',card=card,module=int(result))

    def close(self):
        if not self.suspended:
            return
        try:
            if self.module:
                pactl('unload-module',self.module)
            else:
                cleanup_sink()
        except Exception as exc:
            failed('pulse.release_error',exc)
            try:
                cleanup_sink()
            except Exception as retry:
                failed('pulse.cleanup_failed',retry)
        finally:
            self.suspended=False
            event('pulse.resume',ok=xbmc.audioResume() is not False)
