from lionlog import event, failed, elapsed
import json
import os
import sys
import time
from local_control import call, Unavailable
from urllib.parse import parse_qsl, urlencode
import xbmc
import xbmcgui as gui
import xbmcplugin as plugin
from shared import Soloist,read,save,launch,stop,error,track_id
from spotify_api import login,session,Problem
from catalog import fetch
from metadata import apply,details,names

handle = int(sys.argv[1])
base = 'plugin://plugin.audio.lionstream/'
args = dict(parse_qsl(sys.argv[2].lstrip('?')))
action = 'return_player' if args.pop('action',None)=='return_player' else args.pop('view','home')
dialog = gui.Dialog()
title = 'Lion Stream'
icons = dict(liked='DefaultMusicSongs.png',playlists='DefaultMusicPlaylists.png',
             artists='DefaultMusicArtists.png',albums='DefaultMusicAlbums.png',
             recent='DefaultMusicRecentlyPlayed.png',search='DefaultMusicSearch.png',
             settings='DefaultAddonService.png',
             playlist='DefaultMusicPlaylists.png',artist='DefaultArtist.png',
             album='DefaultAlbumCover.png',track='DefaultAudio.png')
home = [('liked','Liked Songs'),('playlists','Playlists'),('artists','Artists'),
        ('albums','Albums'),('recent','Recently Played'),
        ('search','Search'),('settings','Settings')]
controls = [('import_config','Import configuration'),('web','Sign in to Spotify Web API'),('web_manual','Change Spotify Client ID'),('setup','Configure Soloist'),
            ('pair','Pair with Spotify Connect'),('update','Update Soloist'),
            ('play','Play a track by link or URI'),('stop','Stop playback'),('options','Playback settings'),('logpath','Show log location')]

def url(view,**kwargs):
    return base+'?'+urlencode(dict(view=view,**kwargs))

def item(label,kind='',sub='',art=''):
    li = gui.ListItem(label=label,label2=sub)
    icon=icons.get(kind,'DefaultFolder.png')
    li.setArt({'icon':icon,'thumb':art or icon,'poster':art or icon})
    return li

def folder(view,label,**params):
    plugin.addDirectoryItem(handle,url(view,**params),item(label,view),True)

def cache(action,default,**data):
    try:
        return call(action,**data)
    except Unavailable:
        return default

def history():
    try:
        values=json.loads(read('search-history.json') or b'[]')
    except ValueError:
        return []
    if not isinstance(values,list):
        return []
    return [q for q in values if isinstance(q,str) and q.strip()][:30]

def remember(query):
    previous=history()
    updated=[query]+[q for q in previous if q.casefold()!=query.casefold()][:29]
    if updated!=previous:
        try:
            save('search-history.json',json.dumps(updated,ensure_ascii=False).encode())
        except OSError as exc:
            failed('history.write_failed',exc)

def new_search():
    q=dialog.input('Search Spotify').strip()
    if not q:
        return
    if len(q)>250:
        raise Problem('Enter a search term of up to 250 characters.')
    xbmc.executebuiltin('Container.Update("%s")'%url('results',query=q))

def directory():
    plugin.setProperty(handle,'Lion.ViewMode','tiles' if action=='home' else 'list')
    plugin.addSortMethod(handle,plugin.SORT_METHOD_UNSORTED,'%L','%h')
    if action=='home':
        for view,label in home:
            folder(view,label)
        return
    if action=='settings':
        for v,label in controls:
            li=item(label,'settings')
            plugin.addDirectoryItem(handle,url(v),li,False)
        return
    if action=='search':
        plugin.addDirectoryItem(handle,url('new_search'),item('Search Spotify','search'),False)
        for q in history():
            folder('results',q,query=q)
        return
    if action=='results':
        args.pop('category',None)
    args.pop('offset',None)
    args.pop('cursor',None)
    if action=='album':
        args['album_info']=cache('album',{},key=args.get('key',''))
    refresh=cache('refresh',None,kind=action,params=args)
    if refresh:
        slot,count=refresh
        entries=[]
        for start in range(0,count,100):
            entries.extend(call('entries',slot=slot,start=start))
        nxt={}
    else:
        entries,nxt=fetch(action,**args)
        seen=set()
        while not entries and nxt and tuple(sorted(nxt.items())) not in seen:
            seen.add(tuple(sorted(nxt.items())))
            entries,nxt=fetch(action,**dict(args,**nxt))
        if not entries:nxt={}
        if action=='results':
            remember(args['query'])
        slot=cache('register','',kind=action,params=args,entries=entries,nxt=nxt)
        if not slot:
            while nxt and tuple(sorted(nxt.items())) not in seen:
                seen.add(tuple(sorted(nxt.items())))
                more,nxt=fetch(action,**dict(args,**nxt))
                entries.extend(more)
    if slot:
        plugin.setProperty(handle,'LionStream.Source',slot)
    event('directory.items',count=len(entries),more=bool(nxt))
    if entries:
        plugin.setContent(handle,'files' if action=='results' else {'track':'songs','album':'albums','artist':'artists'}.get(entries[0][0],'files'))
    tracks = [(tid,name,sub,meta) for kind,tid,name,sub,meta in entries if kind=='track']
    if tracks:
        event('directory.tracks',duration=sum(bool(t[3].get('duration')) for t in tracks),
              album=sum(bool(t[3].get('album')) for t in tracks),art=sum(bool(t[3].get('art')) for t in tracks))
    albums={tid:dict(name=name,release_date=str(meta['year'] or ''),artists=[dict(name=sub)],
                     images=[dict(url=meta['art'],width=meta.get('art_pixels'))]) for kind,tid,name,sub,meta in entries if kind=='album'}
    for start in range(0,len(entries),100):
        batch={row[1]:albums[row[1]] for row in entries[start:start+100] if row[0]=='album'}
        if batch:cache('store','',albums=batch)
    index=0
    for kind,tid,name,sub,meta in entries:
        info=' • '.join(filter(None,(kind.title(),sub))) if action=='results' else sub
        li = item(name,kind,info,meta['art'])
        if kind=='album':
            apply(li,(tid,name,sub,meta))
        if kind=='track':
            apply(li,tracks[index])
            link=url('start',slot=slot,index=index,key=tid)
            index+=1
        else:
            link=url(kind,key=tid)
        plugin.addDirectoryItem(handle,link,li,kind!='track')
    if not entries and not nxt:
        dialog.ok(title,'No available items.')

def sign_in(client):
    mon=xbmc.Monitor()
    progress=None
    def ready(path):
        nonlocal progress
        progress=gui.DialogProgress()
        progress.create(title,'Verified: %s[CR]Copy to PC and run Spotify-Authorize.ps1.[CR]Copy spotify-response.json back to Downloads.' % path)
    def cancel(percent):
        progress.update(percent)
        return progress.iscanceled() or mon.abortRequested()
    try:
        ok=login(client,cancel,ready)
    finally:
        if progress is not None:
            progress.close()
    if ok:
        dialog.ok(title,'Signed in to Spotify Web API.')
    return ok


def setup_soloist(key=None):
    from pi_runtime import install,configure,EXE
    progress=gui.DialogProgress()
    try:
        progress.create(title,'Checking Soloist ARM64 and libatomic...')
        if key is None or not EXE.exists():
            install(xbmc.Monitor())
        if key is not None:
            configure(key)
    except RuntimeError as exc:
        raise Problem(str(exc))
    finally:
        progress.close()


def pair_soloist():
    check_setup()
    if not dialog.yesno(title,'Pair now? This replaces the existing Spotify Connect session.'):
        return
    progress=gui.DialogProgress()
    progress.create(title,'Select Lion Kodi in Spotify on the same local network.')
    owner=Soloist(launch,stop)
    try:
        proc=owner.open()
        monitor=xbmc.Monitor()
        for i in range(900):
            if proc.poll() is not None:
                break
            if progress.iscanceled() or monitor.waitForAbort(.2):
                return
            progress.update(i//9)
        code=proc.poll()
    finally:
        try:
            owner.close()
        finally:
            progress.close()
    dialog.ok(title,'Pairing complete.' if code==0 else ('Pairing timed out.' if code is None else error(code)))


def import_config():
    from config_import import read_config
    from pi_runtime import BASE
    client,key=read_config()
    if (BASE/'configured').exists() and not dialog.yesno(title,'Replace the saved Soloist API key with the key from Downloads?'):
        return
    setup_soloist(key)
    save('client_id',client.encode('ascii'))
    dialog.notification(title,'Imported. Remove spotify-config.json from Downloads.',time=4500)
    if sign_in(client):
        pair_soloist()


def control():
    if action=='options':
        import xbmcaddon
        xbmcaddon.Addon().openSettings()
        return
    if action=='logpath':
        from lionlog import PATH
        dialog.ok(title,PATH)
        return
    if action=='stop':
        call('stop')
        return
    if action in ('web','web_manual'):
        saved=read('client_id').decode('ascii',errors='replace')
        client=saved or session().get('client','')
        if action=='web_manual' or not (len(client)==32 and client.isascii() and client.isalnum()):
            client=dialog.input('Spotify Web API • Client ID',client).strip()
        if client and sign_in(client) and client!=saved:
            save('client_id',client.encode('ascii'))
        return
    if cache('busy',False):
        raise Problem('Stop playback first.')
    if action=='import_config':
        import_config()
    elif action=='setup':
        key=dialog.input('Personal Soloist API key',type=gui.INPUT_ALPHANUM,option=gui.ALPHANUM_HIDE_INPUT).strip()
        if key:
            setup_soloist(key)
            dialog.ok(title,'Key saved. Pair with Spotify Connect next.')
    elif action=='update':
        setup_soloist()
        dialog.ok(title,'Soloist updated.')
    elif action=='pair':
        pair_soloist()


def report(message):
    dialog.ok(title,message)

def check_setup():
    from pi_runtime import BASE,EXE
    if not (BASE/'configured').exists() or not EXE.is_file():
        raise Problem('Open Settings and configure Soloist first.')

def resolve():
    if action=='return_player':
        rows=None
    else:
        check_setup()
    if action=='play':
        value=dialog.input('Spotify link or track URI',read('track').decode())
        if not value:
            return None
        tid=track_id(value)
        if not tid:
            raise Problem('Enter an open.spotify.com/track/ link or Spotify track URI.')
        save('track',('spotify:track:'+tid).encode())
        index,rows=0,[[tid,'Lion Stream','Spotify']]
    elif action!='return_player':
        index=int(args['index'])
        rows=None
    if rows and len(rows[index])==3 and session():
        from spotify_api import get
        try:
            t=get('tracks/'+rows[index][0],{})
            rows[index]=[rows[index][0],t['name'],names(t),details(t)]
        except (Problem,KeyError,ValueError):
            pass
    import xbmcaddon
    import xbmcvfs
    if xbmc.getSkinDir()!='skin.lion.material' or not xbmcvfs.exists('special://skin/xml/LionStream.xml'):
        raise Problem('Install and activate Lion Material with the Lion Stream window.')
    if action!='return_player' and xbmc.Player().isPlaying():
        xbmc.Player().stop()
        for _ in range(40):
            if not xbmc.Player().isPlaying():break
            xbmc.sleep(100)
        else:raise Problem('Kodi is still playing. Stop it and try again.')
    path=xbmcvfs.translatePath(xbmcaddon.Addon('plugin.audio.lionstream').getAddonInfo('path'))
    script=os.path.join(path,'player_ui.py')
    if action=='return_player':
        ticket=call('return_player')
        if not ticket:return
    elif rows:
        ticket=call('open',rows=rows,index=index)
    else:
        ticket=call('open',slot=args['slot'],key=args['key'],index=index)
        if not ticket and not call('busy'):
            raise Problem('Reopen this list to refresh its contents.')
    if not ticket:
        raise Problem('The player is already open or closing.')
    xbmc.executebuiltin('RunScript("%s",%s)'%(script.replace('\\','/'),ticket),False)

opening=action in ('play','start','return_player')
listing=action!='new_search' and action not in dict(controls) and not opening
success=False
started=time.monotonic()
views={'home','liked','playlists','artists','albums','recent','search','new_search','results','artist','album','playlist','start','settings','return_player'}|set(dict(controls))
event('ui.open',action=action if action in views else 'unknown',offset=int(args['offset']) if args.get('offset','').isdigit() and len(args['offset'])<10 else 0)
try:
    if action=='new_search':
        new_search()
    elif opening:
        resolve()
    elif listing:
        success=directory() is not False
    else:
        control()
except (Problem,Unavailable,RuntimeError) as exc:
    failed('ui.problem',exc)
    report(str(exc))
except Exception as exc:
    failed('ui.error',exc)
    report('Operation failed (%s).'%type(exc).__name__)
finally:
    event('ui.return',listing=listing,listed=success,elapsed_ms=elapsed(started))
    if handle>=0:
        plugin.endOfDirectory(handle,succeeded=success,cacheToDisc=False)
