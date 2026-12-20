from lionlog import event, failed, elapsed
import os
import tempfile
import base64
import hashlib
import json
import re
import secrets
import time
from pi_runtime import DOWNLOADS

AUTH_DIR = DOWNLOADS / 'LionStream'
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from shared import read, save

CALLBACK = 'http://127.0.0.1:43821/callback'
SCOPE = 'user-library-read playlist-read-private playlist-read-collaborative user-follow-read user-read-recently-played'
PAGE = 50
AUTH = 'https://accounts.spotify.com/'
LOGIN = 'Open Settings and select Authorization.'

class Problem(Exception):
    pass

def publish_request(path, obj):
    payload = json.dumps(obj).encode('utf-8')
    stage = 'prepare folder'
    event('oauth.request.start',path=str(path))
    try:
        path.parent.mkdir(exist_ok=True)
        stage = 'write'
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.lionstream-', delete=False) as out:
            out.write(payload)
            out.flush()
            os.fchmod(out.fileno(),0o644)
            os.fsync(out.fileno())
        stage = 'publish'
        os.replace(out.name,path)
        stage = 'verify'
        size = path.stat().st_size
        if not path.is_file() or size != len(payload) or path.read_bytes() != payload:
            event('oauth.request.failed',stage='verify',path=str(path),size=size,verified=False)
            raise Problem('Request file verification failed.[CR]'+str(path))
    except OSError as exc:
        event('oauth.request.failed',stage=stage.replace(' ','_'),path=str(path),
              errno=exc.errno,verified=False)
        raise Problem('Cannot %s: %s[CR]%s (errno %s)' %
                      (stage,path,exc.strerror or type(exc).__name__,exc.errno)) from None
    event('oauth.request.ready',path=str(path),size=size,verified=True)


def login(client, cancel, ready=None):
    if not re.fullmatch('[a-zA-Z0-9]{32}',client):
        raise Problem('Enter the 32-character Client ID of your Spotify app.')
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    state = secrets.token_urlsafe(32)
    request_file = AUTH_DIR / 'spotify-request.json'
    response = AUTH_DIR / 'spotify-response.json'
    obj = dict(client_id=client, state=state, code_challenge=challenge)
    publish_request(request_file,obj)
    if ready:
        ready(request_file)
    start = time.monotonic()
    import xbmc
    while time.monotonic()-start < 900:
        if cancel(int((time.monotonic()-start)/9)):
            event('oauth.wait.cancelled')
            return False
        xbmc.sleep(500)
        try:
            if not response.is_file() or response.stat().st_size>32768:
                continue
            data=json.loads(response.read_text(encoding='utf-8-sig'))
        except (OSError,ValueError):
            continue
        if not isinstance(data,dict) or data.get('state') != state:
            continue
        code=data.get('code')
        if not isinstance(code,str) or not code:
            raise Problem('Invalid sign-in response. Start sign-in again.')
        exchange(client,grant_type='authorization_code',code=code,
                 code_verifier=verifier,redirect_uri=CALLBACK)
        return True
    raise Problem('Sign-in timed out. Create a fresh request and repeat.')

def request(req):
    endpoint=re.sub(r'/[A-Za-z0-9]{22}(?=/|$)','/id',urlsplit(req.full_url).path)
    started=time.monotonic()
    event('api.request',method=req.get_method(),endpoint=endpoint)
    try:
        with urlopen(req, timeout=15) as response:
            obj=json.load(response)
            event('api.response',status=response.status,elapsed_ms=elapsed(started))
            return obj
    except HTTPError as exc:
        event('api.rejected',status=exc.code,elapsed_ms=elapsed(started))
        if exc.code == 429:
            delay = exc.headers.get('Retry-After','')
            raise Problem('Spotify rate limit. '+('Try again in '+delay+' seconds.' if delay.isdigit() else 'Try again later.'))
        if exc.code == 403:
            raise Problem('Spotify denied access (403). Check account permissions and sign in again under Settings > Authorization.')
        raise
    except (OSError,URLError,ValueError) as exc:
        failed('api.failure',exc)
        raise Problem('No response from Spotify. Check the network and system clock.')

def exchange(client, cache_scope=None, **fields):
    event('oauth.exchange',grant=fields.get('grant_type'))
    req = Request(AUTH+'api/token',data=urlencode(dict(fields,client_id=client)).encode())
    try:
        result = request(req)
    except HTTPError as exc:
        raise Problem('Spotify OAuth HTTP %d. '%exc.code+LOGIN)
    refresh = result.get('refresh_token') or fields.get('refresh_token')
    if not refresh or not result.get('access_token') or 'user-library-read' not in result.get('scope',SCOPE).split():
        raise Problem(LOGIN)
    data = dict(cache_scope=cache_scope or secrets.token_hex(16),client=client,scope=result.get('scope', SCOPE),access=result['access_token'], refresh=refresh,
                until=time.time()+int(result.get('expires_in',3600))-90)
    save('web.bin',json.dumps(data).encode())
    return data

def session():
    raw = read('web.bin')
    if raw:
        try:
            return json.loads(raw)
        except (ValueError,RuntimeError):
            pass
    return {}

def get(path, params, required=''):
    data = session()
    if not data or (required and required not in data.get('scope','user-library-read').split()):
        raise Problem(LOGIN)
    url = 'https://api.spotify.com/v1/'+path+'?'+urlencode(params)
    for attempt in range(2):
        if attempt or time.time() >= data['until']:
            data = exchange(data['client'], cache_scope=data.get('cache_scope','initial'), grant_type='refresh_token',refresh_token=data['refresh'])
        try:
            return request(Request(url,headers={'Authorization':'Bearer '+data['access']}))
        except HTTPError as exc:
            if exc.code == 404 and path.startswith('playlists/'):
                raise Problem('Spotify does not expose the tracks in this playlist through the Web API.')
            if exc.code != 401 or attempt:
                raise Problem(LOGIN if exc.code == 401 else 'Spotify HTTP %s'%exc.code)
