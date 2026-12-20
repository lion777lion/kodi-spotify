import base64
import hashlib
import json
import os
import re
import secrets
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from shared import read, save, protect, track_id

CALLBACK = 'http://127.0.0.1:43821/callback'
SCOPE = 'user-library-read'
PAGE = 50
AUTH = 'https://accounts.spotify.com/'
LOGIN = 'Выполни «Войти в Spotify Web API» в главном меню Lion Stream.'

class Problem(Exception):
    pass

class Callback(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        target = urlsplit(self.path)
        args = parse_qs(target.query)
        if (self.headers.get('Host') != urlsplit(CALLBACK).netloc or
                target.path != '/callback' or args.get('state') != [self.server.state]):
            self.send_error(400)
            return
        self.server.result = args.get('code',[''])[0]
        self.send_response(200)
        self.send_header('Content-Type','text/plain; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.send_header('Referrer-Policy','no-referrer')
        self.end_headers()
        self.wfile.write('Вернись в Kodi для проверки входа. Эту вкладку можно закрыть.'.encode())

class Receiver(HTTPServer):
    allow_reuse_address = False
    def get_request(self):
        conn, addr = super().get_request()
        conn.settimeout(2)
        return conn, addr
    def handle_error(self, *args):
        pass

def login(client, cancel, launch_browser=None):
    if not re.fullmatch('[a-zA-Z0-9]{32}',client):
        raise Problem('Проверь Client ID приложения Spotify, ожидается 32 символа.')
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    try:
        listener = Receiver(('127.0.0.1',43821),Callback)
    except OSError:
        raise Problem('Не удалось открыть локальный порт 43821. Проверь, свободен ли он.')
    with listener as server:
        server.timeout = .25
        server.state = secrets.token_urlsafe(32)
        server.result = None
        url = AUTH+'authorize?'+urlencode(dict(client_id=client, response_type='code',
              redirect_uri=CALLBACK, state=server.state, scope=SCOPE,
              code_challenge_method='S256',code_challenge=challenge,show_dialog='true'))
        (launch_browser or os.startfile)(url)
        start = time.monotonic()
        while server.result is None:
            elapsed = time.monotonic()-start
            if elapsed >= 180:
                raise Problem('Время входа истекло. Проверь Redirect URI в Dashboard.')
            if cancel(int(elapsed/1.8)):
                return False
            server.handle_request()
        if not server.result:
            raise Problem('Доступ к медиатеке не предоставлен.')
    exchange(client, grant_type='authorization_code',code=server.result,
             code_verifier=verifier, redirect_uri=CALLBACK)
    return True

def request(req):
    try:
        with urlopen(req, timeout=15) as response:
            return json.load(response)
    except HTTPError as exc:
        if exc.code == 429:
            delay = exc.headers.get('Retry-After','')
            raise Problem('Лимит Spotify. '+('Повтори через '+delay+' с.' if delay.isdigit() else 'Повтори позже.'))
        if exc.code == 403:
            raise Problem('Spotify 403. Проверь доступ аккаунта к приложению и разрешение user-library-read.')
        raise
    except (OSError,URLError,ValueError):
        raise Problem('Нет ответа Spotify. Проверь подключение и сертификаты Windows.')

def exchange(client, **fields):
    req = Request(AUTH+'api/token',data=urlencode(dict(fields,client_id=client)).encode())
    try:
        result = request(req)
    except HTTPError as exc:
        raise Problem('Spotify OAuth HTTP %d. '%exc.code+LOGIN)
    refresh = result.get('refresh_token') or fields.get('refresh_token')
    if not refresh or not result.get('access_token') or SCOPE not in result.get('scope',SCOPE).split():
        raise Problem(LOGIN)
    data = dict(client=client,access=result['access_token'], refresh=refresh,
                until=time.time()+int(result.get('expires_in',3600))-90)
    save('web.bin',protect(json.dumps(data).encode()))
    return data

def session():
    raw = read('web.bin')
    if raw:
        try:
            return json.loads(protect(raw,True))
        except (ValueError,RuntimeError):
            pass
    return {}

def liked(offset):
    data = session()
    if not data:
        raise Problem(LOGIN)
    url = 'https://api.spotify.com/v1/me/tracks?'+urlencode(dict(limit=PAGE,offset=offset))
    for attempt in range(2):
        if attempt or time.time() >= data['until']:
            data = exchange(data['client'], grant_type='refresh_token',refresh_token=data['refresh'])
        try:
            page = request(Request(url,headers={'Authorization':'Bearer '+data['access']}))
            break
        except HTTPError as exc:
            if exc.code != 401 or attempt:
                raise Problem(LOGIN if exc.code == 401 else 'Spotify HTTP %s'%exc.code)
    rows = []
    for entry in page['items']:
        t = (entry or {}).get('track') or {}
        tid = track_id(t.get('id') or '')
        if not tid or t.get('is_local') or t.get('is_playable') is False:
            continue
        artists = ', '.join(a.get('name','') for a in t.get('artists') or [])
        rows.append((tid,' — '.join(filter(None,[artists,t.get('name') or tid]))))
    return rows, bool(page.get('next'))
