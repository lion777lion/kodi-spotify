from lionlog import event, failed, elapsed
import os
import sys
import time
from local_control import call, Unavailable
from urllib.parse import parse_qsl, urlencode
import xbmc
import xbmcgui as gui
import xbmcplugin as plugin
from shared import blocked,reset_failure,playback_failure,read,save,protect,launch,stop,error,track_id,wav_mode
from spotify_api import login,session,Problem
from catalog import fetch
from metadata import apply,details,names

handle = int(sys.argv[1])
base = 'plugin://plugin.audio.lionstream/'
args = dict(parse_qsl(sys.argv[2].lstrip('?')))
action = args.pop('view','home')
dialog = gui.Dialog()
title = 'Lion Stream'
icons = dict(liked='DefaultMusicSongs.png',playlists='DefaultMusicPlaylists.png',
             artists='DefaultMusicArtists.png',albums='DefaultMusicAlbums.png',
             recent='DefaultMusicRecentlyPlayed.png',search='DefaultMusicSearch.png',
             made='DefaultMusicGenres.png',settings='DefaultAddonService.png',
             playlist='DefaultMusicPlaylists.png',artist='DefaultArtist.png',
             album='DefaultAlbumCover.png',track='DefaultAudio.png')
home = [('liked','Liked Songs'),('playlists','Playlists'),('artists','Artists'),
        ('albums','Albums'),('made','Made For You'),('recent','Recently Played'),
        ('search','Search'),('settings','Settings')]
controls = [('web','Sign in to Spotify Web API'),('setup','Configure Soloist'),
            ('pair','Pair with Spotify Connect'),('check','Check VB-CABLE'),
            ('play','Play a track by link or URI'),('stop','Stop playback'),('format','WAV mode'),('logpath','Show log location')]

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

def directory():
    plugin.setProperty(handle,'Lion.ViewMode','tiles' if action=='home' else 'list')
    plugin.addSortMethod(handle,plugin.SORT_METHOD_UNSORTED,'%L','%h')
    if action=='home':
        for view,label in home:
            folder(view,label)
        return
    if action=='settings':
        if blocked():
            plugin.addDirectoryItem(handle,url('reseterror'),item('Reset playback error','settings'),False)
        for v,label in controls:
            li=item(label,'settings',wav_mode() if v=='format' else '')
            if v=='play':
                li.setProperty('IsPlayable','true')
            plugin.addDirectoryItem(handle,url(v),li,False)
        return
    if action=='search':
        for cat in ('track','artist','album','playlist'):
            folder('results',cat.title()+'s',category=cat)
        return
    if action=='results' and not args.get('query'):
        q = dialog.input('Search '+args.get('category','track')+'s').strip()
        if not q:
            return False
        args['query']=q
    if 'offset' in args:
        args['offset']=int(args['offset'])
    if action=='album':
        args['album_info']=cache('album',{},key=args.get('key',''))
    entries,nxt = fetch(action,**args)
    args.pop('album_info',None)
    if action=='made':
        # Skip empty pages of user playlists, bounding requests in large libraries.
        for _ in range(4):
            if entries or not nxt:
                break
            args.update(nxt)
            entries,nxt=fetch(action,**args)
    event('directory.items',count=len(entries),more=bool(nxt))
    if entries:
        plugin.setContent(handle,{'track':'songs','album':'albums','artist':'artists'}.get(entries[0][0],'files'))
    tracks = [(tid,name,sub,meta) for kind,tid,name,sub,meta in entries if kind=='track']
    if tracks:
        event('directory.tracks',duration=sum(bool(t[3].get('duration')) for t in tracks),
              album=sum(bool(t[3].get('album')) for t in tracks),art=sum(bool(t[3].get('art')) for t in tracks))
    albums={tid:dict(name=name,release_date=str(meta['year'] or ''),artists=[dict(name=sub)],
                     images=[dict(url=meta['art'])]) for kind,tid,name,sub,meta in entries if kind=='album'}
    if tracks or albums:
        slot=cache('store','',rows=tracks,albums=albums)
    for index,(kind,tid,name,sub,meta) in enumerate(entries):
        li = item(name,kind,sub,meta['art'])
        if kind=='album':
            apply(li,(tid,name,sub,meta))
        if kind=='track':
            apply(li,tracks[index])
            li.setProperty('IsPlayable','true')
            link=url('start',slot=slot,index=index,key=tid)
        else:
            link=url(kind,key=tid)
        plugin.addDirectoryItem(handle,link,li,kind!='track')
    if nxt:
        folder(action,'Next page',**dict(args,**nxt))
    elif not entries:
        dialog.ok(title,'No saved Spotify playlists found.' if action=='made' else 'No available items.')

def control():
    if action=='reseterror':
        reset_failure()
        event('playback.unblocked')
        dialog.notification(title,'Playback enabled. Select a track.',time=3000)
        xbmc.executebuiltin('Container.Refresh')
        return
    if action=='format':
        choice=dialog.select('WAV mode for the next session',
                             ['Short blocks', 'Standard'],
                             preselect=int(wav_mode()=='Standard'))
        if choice in (0,1):
            save('wav036',(b'short',b'standard')[choice])
            xbmc.executebuiltin('Container.Refresh')
        return
    if action=='logpath':
        from lionlog import PATH
        dialog.ok(title,PATH)
        return
    if action=='stop':
        call('stop')
        return
    if action=='web':
        client = dialog.input('Spotify Web API • Client ID',session().get('client','')).strip()
        if not client:
            return
        progress=gui.DialogProgress()
        progress.create(title,'Approve read access in your browser on this PC. Use Alt+Tab to switch.')
        mon=xbmc.Monitor()
        def cancel(percent):
            progress.update(percent)
            return progress.iscanceled() or mon.abortRequested()
        try:
            ok=login(client,cancel)
        finally:
            progress.close()
        if ok:
            dialog.ok(title,'Signed in to Spotify Web API.')
        return
    if action=='check':
        from cable import device
        dialog.ok(title,device()[1]+' detected. Audio routing is checked during playback.')
        return
    if cache('busy',False):
        raise Problem('Stop playback first.')
    if action=='setup':
        exe=dialog.browseSingle(1,'Select the official soloist.exe','files','.exe')
        if not exe:
            return
        if os.path.basename(exe).lower()!='soloist.exe' or not os.path.isfile(exe):
            raise Problem('Select a local soloist.exe file.')
        key=dialog.input('Personal Soloist API key',type=gui.INPUT_ALPHANUM,option=gui.ALPHANUM_HIDE_INPUT).strip()
        if key:
            save('key.bin',protect(key.encode()))
            save('exe',exe.encode())
            dialog.ok(title,'Key saved for this Windows user. Pair with Spotify Connect next.')
    elif action=='pair':
        check_setup()
        if not dialog.yesno(title,'Pair now? This replaces the existing Spotify Connect session.'):
            return
        progress=gui.DialogProgress()
        progress.create(title,'Select Lion Kodi in Spotify on the same local network.')
        proc=None
        try:
            proc=launch()
            monitor=xbmc.Monitor()
            for i in range(900):
                if proc.poll() is not None:
                    break
                if progress.iscanceled() or monitor.waitForAbort(.2):
                    return
                progress.update(i//9)
            code=proc.poll()
        finally:
            stop(proc)
            progress.close()
        dialog.ok(title,'Pairing complete.' if code==0 else ('Pairing timed out.' if code is None else error(code)))

def report(message):
    if playable:
        playback_failure(message)
    else:
        dialog.ok(title,message)

def check_setup():
    if not read('key.bin') or not os.path.isfile(read('exe').decode()):
        raise Problem('Open Settings and configure Soloist first.')

def resolve():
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
    else:
        index=int(args['index'])
        rows=call('page',slot=args['slot'])
        if not 0<=index<len(rows) or rows[index][0]!=args['key']:
            event('resolve.cache_miss')
            if not track_id(args['key']):
                raise Problem('Reopen this list to refresh its contents.')
            index,rows=0,[[args['key'],'Lion Stream','Spotify']]
    if len(rows[index])==3 and session():
        from spotify_api import get
        try:
            t=get('tracks/'+rows[index][0],{})
            rows[index]=[rows[index][0],t['name'],names(t),details(t)]
        except (Problem,KeyError,ValueError):
            pass
    from shared import audio_item
    event('resolve.request',index=index,size=len(rows))
    answer=call('resolve',index=index,rows=rows)
    if not answer:
        return None
    if 'error' in answer:
        raise Problem(answer['error'])
    path=answer['path']
    if not path.startswith('http://127.0.0.1:') or not path.endswith('.wav'):
        raise Problem('Invalid local stream address.')
    event('resolve.reuse' if answer.get('reuse') else 'resolve.response',index=index)
    return audio_item(path,rows[index]),answer.get('ticket')

playable=action in ('play','start')
listing=action not in dict(controls) and action!='reseterror' and not playable
success=False
resolved=None
selection_ticket=None
started=time.monotonic()
views={'home','liked','playlists','artists','albums','made','recent','search','results','artist','album','playlist','start','settings'}|set(dict(controls))
event('ui.open',action=action if action in views else 'unknown',offset=int(args['offset']) if args.get('offset','').isdigit() and len(args['offset'])<10 else 0)
try:
    if playable:
        if blocked():
            event('resolve.suppressed')
        else:
            result=resolve()
            if result is not None:
                resolved,selection_ticket=result
    elif listing:
        success=directory() is not False
    else:
        control()
except (Problem,Unavailable) as exc:
    failed('ui.problem',exc)
    report(str(exc))
except LookupError as exc:
    failed('ui.lookup',exc)
    report('CABLE Output was not found.' if action=='check' else 'Invalid response: '+type(exc).__name__)
except Exception as exc:
    failed('ui.error',exc)
    report('Operation failed (%s).'%type(exc).__name__)
finally:
    event('ui.return',listing=listing,listed=success,resolved=resolved is not None,elapsed_ms=elapsed(started))
    if playable:
        event("resolve.enter")
        plugin.setResolvedUrl(handle,resolved is not None,resolved if resolved is not None else gui.ListItem())
        event("resolve.exit")
        if resolved is not None and selection_ticket:
            try:
                event('resolve.confirm',accepted=call('resolved',ticket=selection_ticket))
            except Unavailable as exc:
                failed('resolve.confirm_failed',exc)
    elif handle>=0:
        plugin.endOfDirectory(handle,succeeded=success,cacheToDisc=False)
