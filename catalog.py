from spotify_api import get, PAGE, Problem, session
from list_cache import cached
from shared import track_id
from metadata import details

def artists(t):
    return ', '.join(a.get('name','') for a in t.get('artists') or [] if a)

def fetch(kind, key='', offset=0, cursor='', query='', album_info=None):
    account=session()
    scope=account.get('cache_scope','initial') if account else None
    params=(key,offset,cursor,query,album_info)
    return cached(scope,kind,params,lambda:_fetch(kind,*params))


def _fetch(kind,key,offset,cursor,query,album_info):
    params = dict(limit=PAGE,offset=offset)
    scope = ''
    wrap = ''
    entity = 'track'
    if kind == 'liked':
        path = 'me/tracks'
    elif kind == 'playlists':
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
    elif kind == 'results':
        return search(query,offset)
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
    entries = parse_items(page,kind,entity,parent)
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


def parse_items(page,kind,entity,parent):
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
        sub = {'artist':'','playlist':owner.get('display_name') or '',
               'album':artists(obj),'track':artists(obj)}[entity]
        meta = details(obj,obj if entity=='album' else parent)
        entries.append((entity,ident,obj.get('name') or ident,sub,meta))
    return entries


def search(query,offset):
    from itertools import zip_longest
    types=('track','artist','album','playlist')
    if not 0 <= offset <= 990 or not 1 <= len(query.strip()) <= 250:
        raise Problem('Enter a search term of up to 250 characters.')
    result=get('search',dict(q=query,type=','.join(types),limit=10,offset=offset))
    pages=[result.get(t+'s') or {} for t in types]
    groups=[parse_items(page,'results',t,{}) for page,t in zip(pages,types)]
    rows=[row for batch in zip_longest(*groups) for row in batch if row]
    more=offset+10<=990 and any(page.get('next') for page in pages)
    return rows,dict(offset=offset+10) if more else {}
