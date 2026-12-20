from spotify_api import get, PAGE, Problem
from shared import track_id
from metadata import details

def artists(t):
    return ', '.join(a.get('name','') for a in t.get('artists') or [] if a)

def fetch(kind, key='', offset=0, cursor='', query='', category='track', album_info=None):
    params = dict(limit=PAGE,offset=offset)
    scope = ''
    wrap = ''
    entity = 'track'
    if kind == 'liked':
        path = 'me/tracks'
    elif kind in ('playlists','made'):
        path,scope,entity = 'me/playlists','playlist-read-private','playlist'
    elif kind == 'artists':
        path,scope,entity = 'me/following','user-follow-read','artist'
        params,wrap = dict(type='artist',limit=PAGE),'artists'
        if cursor:
            params['after']=cursor
    elif kind == 'albums':
        path,entity = 'me/albums','album'
    elif kind == 'recent':
        path,scope = 'me/player/recently-played','user-read-recently-played'
        params = dict(limit=PAGE)
        if cursor:
            params['before']=cursor
    elif kind == 'results' and category in ('track','artist','album','playlist'):
        path,entity,wrap = 'search',category,category+'s'
        params.update(q=query,type=category,limit=10)
    elif key and track_id(key)==key and kind in ('album','artist','playlist'):
        path = {'album':'albums/%s/tracks','artist':'artists/%s/albums',
                'playlist':'playlists/%s/items'}[kind]%key
        if kind == 'artist':
            params['limit']=10
            entity = 'album'
    else:
        raise Problem('Unknown directory.')
    result = get(path,params,scope)
    parent = {}
    if kind=='album':
        parent = album_info or {}
    page = result.get(wrap) or {} if wrap else result
    entries = []
    for entry in page.get('items') or []:
        if not entry:
            continue
        obj = entry
        if kind in ('liked','recent'):
            obj = entry.get('track')
        elif kind == 'playlist':
            obj = entry.get('item') or entry.get('track')
        elif kind == 'albums':
            obj = entry.get('album')
        if not obj or obj.get('type',entity)!=entity or obj.get('is_local') or obj.get('is_playable') is False:
            continue
        ident = track_id(obj.get('id') or '')
        if not ident:
            continue
        owner = obj.get('owner') or {}
        if kind=='made' and owner.get('id')!='spotify':
            continue
        sub = {'artist':'','playlist':owner.get('display_name') or '',
               'album':artists(obj),'track':artists(obj)}[entity]
        meta = details(obj,obj if entity=='album' else parent)
        entries.append((entity,ident,obj.get('name') or ident,sub,meta))
    nxt = {}
    if page.get('next'):
        if kind in ('artists','recent'):
            direction = 'after' if kind=='artists' else 'before'
            token = (page.get('cursors') or {}).get(direction)
            if token and str(token)!=cursor:
                nxt = dict(cursor=str(token))
        else:
            nxt = dict(offset=offset+int(page.get('limit') or params['limit']))
    return entries,nxt
