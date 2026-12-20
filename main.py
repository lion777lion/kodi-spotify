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
from shared import Soloist,read,save,launch,stop,error
from spotify_api import login,file_login,session,Problem,AUTH_DIR
from catalog import fetch
from metadata import apply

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
controls = [('authorize','Authorization'),('options','Playback settings'),
            ('update','Update Soloist'),('logpath','Show log location')]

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
    method=dialog.select('Spotify Web API',['Open browser on this PC','Use PowerShell files'])
    if method<0:return False
    mon=xbmc.Monitor()
    progress=None
    def ready(path):
        nonlocal progress
        dialog.textviewer('Spotify Web API | PowerShell',
            'Open this folder on Windows[CR]%s[CR][CR]'
            'Run .\\Spotify-Authorize.ps1 in PowerShell in that folder. Approve access in the browser. '
            'The script saves spotify-response.json beside it.[CR][CR]'
            'Press Back to let Kodi check the response.' % path.parent)
        progress=gui.DialogProgress()
        progress.create(title,'Verified: %s[CR]Waiting for spotify-response.json.' % path)
    def cancel(percent):
        progress.update(percent)
        return progress.iscanceled() or mon.abortRequested()
    try:
        if method==1:
            return file_login(client,cancel,ready)
        progress=gui.DialogProgress()
        progress.create(title,'Approve Spotify access in your browser. Use Alt+Tab to switch back to Kodi.')
        return login(client,cancel)
    finally:
        if progress is not None:progress.close()


def setup_soloist(key=None):
    from win_runtime import install,configure,executable
    progress=gui.DialogProgress()
    try:
        progress.create(title,'Checking Soloist for Windows x64...')
        if key is None or not executable().is_file():
            install(xbmc.Monitor())
        if key is not None:
            configure(key)
    except RuntimeError as exc:
        raise Problem(str(exc))
    finally:
        progress.close()


def pair_soloist():
    check_setup()
    dialog.textviewer('Spotify Connect | Pair your device',
        'Open Spotify on a phone or PC on the same local network.[CR][CR]'
        'Press Back, then confirm pairing in Kodi. In Spotify, play a song, open the device list and select Lion Kodi within 3 minutes.')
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
    if code==0:
        save('auth_step',b'done')
        dialog.ok(title,'Spotify Connect paired. Setup complete.')
    else:
        dialog.ok(title,'Pairing timed out.' if code is None else error(code))


def authorize():
    from config_import import prepare_files,read_config
    from win_runtime import executable
    prepare_files()
    web=session()
    client=read('client_id').decode('ascii',errors='replace') or web.get('client','')
    configured=bool(read('key.bin')) and len(client)==32 and client.isascii() and client.isalnum()
    stage=read('auth_step')
    if not configured:
        choice='config'
    else:
        needs_web=stage==b'web' or not web or web.get('client')!=client
        if needs_web:
            actions=[('web','Continue Spotify Web API sign-in')]
        elif stage==b'pair':
            actions=[('pair','Continue Spotify Connect pairing'),('web','Sign in again to Spotify Web API')]
        else:
            actions=[('web','Sign in again to Spotify Web API'),('pair','Pair again with Spotify Connect')]
        actions.append(('config','Replace configuration from file'))
        selected=dialog.select('Authorization | Saved settings',[label for _,label in actions])
        if selected<0:return
        choice=actions[selected][0]
    if choice=='config':
        dialog.textviewer('Authorization | Configure on your PC',
            'Open this folder in File Explorer[CR]%s[CR][CR]'
            '1. Open spotify-config.json in a text editor. Enter your Spotify app Client ID and personal Soloist API key between the empty quotes. Do not enter a client secret.[CR][CR]'
            '2. In your Spotify app dashboard, check the redirect URI[CR]http://127.0.0.1:43821/callback[CR][CR]'
            '3. Save the file. Press Back, then confirm to install Soloist and import the keys.' % AUTH_DIR)
        if not dialog.yesno(title,'Import spotify-config.json now? This replaces any saved Soloist key.'):
            return
        client,key=read_config()
        setup_soloist(key)
        save('client_id',client.encode('ascii'))
        save('auth_step',b'web')
        stage=b'web'
        dialog.ok(title,'Configuration saved. Remove the filled spotify-config.json from the LionStream folder. Continue to sign in.')
    elif not executable().is_file():
        setup_soloist()
    if choice!='pair':
        if not sign_in(client):return
        if stage!=b'web' and web:
            dialog.ok(title,'Spotify Web API sign-in complete. Existing pairing preserved.')
            return
        save('auth_step',b'pair')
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
    if cache('busy',False):
        raise Problem('Stop playback first.')
    if action=='authorize':
        authorize()
    elif action=='update':
        setup_soloist()
        dialog.ok(title,'Soloist updated.')


def report(message):
    dialog.ok(title,message)

def check_setup():
    from win_runtime import executable
    if not read('key.bin'):
        raise Problem('Open Settings > Authorization first.')
    if not executable().is_file():
        raise Problem('Open Settings > Update Soloist to restore the receiver.')

def resolve():
    if action!='return_player':
        check_setup()
        index=int(args['index'])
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
    else:
        ticket=call('open',slot=args['slot'],key=args['key'],index=index)
        if not ticket and not call('busy'):
            raise Problem('Reopen this list to refresh its contents.')
    if not ticket:
        raise Problem('The player is already open or closing.')
    xbmc.executebuiltin('RunScript("%s",%s)'%(script.replace('\\','/'),ticket),False)

opening=action in ('start','return_player')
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
