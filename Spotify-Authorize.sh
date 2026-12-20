#!/usr/bin/env bash
# Run on the computer with the browser. No network share or Kodi login required.
set -euo pipefail
umask 077
cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")"
if [[ ! -r spotify-request.json || ! -f spotify-request.json ]]; then
    echo 'Copy the current spotify-request.json beside Spotify-Authorize.sh.' >&2
    exit 1
fi
if ! command -v python3 >/dev/null; then
    echo 'Python 3 is required for JSON and the local browser callback.' >&2
    exit 1
fi

open_browser() {
    local url="$1"
    printf 'Approve access on this computer within 5 minutes. If needed, open this URL:\n%s\n' "$url"
    local browser
    for browser in xdg-open wslview open; do
        if command -v "$browser" >/dev/null; then
            "$browser" "$url" </dev/null >/dev/null 2>&1 &
            break
        fi
    done
}

# The listener binds before the URL is handed to the browser.
listen_for_spotify() {
    python3 -I -u - <<'PY'
import json
import os
import re
import tempfile
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

try:
    with open('spotify-request.json',encoding='utf-8-sig') as source:
        request=json.loads(source.read(16385))
    if not isinstance(request,dict):
        raise ValueError()
    for name,pattern in (('state',r'[A-Za-z0-9_-]{43}'),
                         ('client_id',r'[A-Za-z0-9]{32}'),
                         ('code_challenge',r'[A-Za-z0-9_-]{43}')):
        if not re.fullmatch(pattern,request.get(name,'')):
            raise ValueError()
except (ValueError,TypeError,OSError,RecursionError):
    raise SystemExit('Invalid request. Copy a fresh spotify-request.json from Kodi.')

host='127.0.0.1:43821'
params=dict(client_id=request['client_id'],response_type='code',
            redirect_uri='http://'+host+'/callback',
            scope='user-library-read playlist-read-private playlist-read-collaborative user-follow-read user-read-recently-played',
            state=request['state'],code_challenge_method='S256',
            code_challenge=request['code_challenge'],show_dialog='true')

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def reply(self,status,body):
        self.send_response(status)
        self.send_header('Content-Type','text/plain; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.send_header('Referrer-Policy','no-referrer')
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        target=urlsplit(self.path)
        args=parse_qs(target.query,keep_blank_values=True)
        if (self.headers.get('Host')!=host or target.path!='/callback'
                or args.get('state')!=[request['state']]):
            return self.reply(400,'Wrong request. Use the current Spotify sign-in tab.')
        codes=args.get('code',[])
        if 'error' in args or len(codes)!=1 or not codes[0]:
            self.server.result='Spotify access was denied. Start sign-in again.'
            return self.reply(400,self.server.result)
        try:
            with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir='.',delete=False) as out:
                json.dump(dict(state=request['state'],code=codes[0]),out)
            os.replace(out.name,'spotify-response.json')
        except OSError:
            self.server.result='Could not save spotify-response.json. Check folder permissions.'
            return self.reply(500,self.server.result)
        self.server.result=True
        self.reply(200,'Copy spotify-response.json to Downloads/LionStream on the Pi. You can close this tab.')

class Listener(HTTPServer):
    def get_request(self):
        conn,address=super().get_request()
        conn.settimeout(2)
        return conn,address
    def handle_error(self,*args):
        pass

try:
    server=Listener(('127.0.0.1',43821),Handler)
except OSError:
    raise SystemExit('Cannot listen on 127.0.0.1:43821. Close any other sign-in process.')
with server:
    server.result=None
    server.timeout=0.5
    print('https://accounts.spotify.com/authorize?'+urlencode(params))
    deadline=time.monotonic()+300
    while server.result is None and time.monotonic()<deadline:
        server.handle_request()
    if server.result is not True:
        raise SystemExit(server.result or 'Sign-in timed out. Create a fresh request in Kodi.')
PY
}

listen_for_spotify | while IFS= read -r url; do
    open_browser "$url"
done
printf 'Copy %s/spotify-response.json to Downloads/LionStream on the Pi.\n' "$PWD"
