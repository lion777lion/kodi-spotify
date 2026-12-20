import os
import sys
import time
import json
import secrets
from urllib.parse import parse_qsl, urlencode
import xbmc
import xbmcgui as gui
import xbmcplugin as plugin
from shared import PROP,read,save,protect,launch,stop,error,track_id
from spotify_api import login,session,Problem
from lion_rows import add_rows
from catalog import fetch
from metadata import apply,details,names

handle = int(sys.argv[1])
base = 'plugin://plugin.audio.lionstream/'
args = dict(parse_qsl(sys.argv[2].lstrip('?')))
action = args.pop('view','home')
dialog = gui.Dialog()
window = gui.Window(10000)
title = 'Lion Stream'
icons = dict(liked='DefaultMusicSongs.png',playlists='DefaultMusicPlaylists.png',
             artists='DefaultMusicArtists.png',albums='DefaultMusicAlbums.png',
             recent='DefaultMusicRecentlyPlayed.png',search='DefaultMusicSearch.png',
             made='DefaultMusicGenres.png',settings='DefaultAddonService.png',
             playlist='DefaultMusicPlaylists.png',artist='DefaultArtist.png',
             album='DefaultAlbumCover.png',track='DefaultAudio.png')
home = [
    [('liked','Liked Songs'),('playlists','Playlists'),('artists','Artists')],
    [('albums','Albums'),('made','Made For You'),('recent','Recently Played')],
    [('search','Search'),('settings','Settings')]]
controls = [('web','Sign in to Spotify Web API'),('setup','Configure Soloist'),
            ('pair','Pair with Spotify Connect'),('check','Check VB-CABLE'),
            ('play','Play a track by link or URI'),('stop','Stop playback'),('seekmode','Seekable playback')]

def url(view,**kwargs):
    return base+'?'+urlencode(dict(view=view,**kwargs))

def item(label,kind='',sub='',art=''):
    li = gui.ListItem(label=label,label2=sub)
    icon=icons.get(kind,'DefaultFolder.png')
    li.setArt({'icon':icon,'thumb':art or icon,'poster':art or icon})
    return li

def folder(view,label,**params):
    plugin.addDirectoryItem(handle,url(view,**params),item(label,view),True)

def directory():
    if action=='home':
        rows = [('center',[(url(v),item(label,v),True) for v,label in group]) for group in home]
        add_rows(handle,rows)
        return
    plugin.setProperty(handle,'Lion.ViewMode','list')
    plugin.setProperty(handle,'Lion.Layout','')
    plugin.addSortMethod(handle,plugin.SORT_METHOD_UNSORTED,'%L','%h')
    if action=='settings':
        for v,label in controls:
            state=('Off' if read('live')==b'1' else 'On') if v=='seekmode' else ''
            li=item(label,'settings',state)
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
        args['album_info']=json.loads(window.getProperty(PROP+'.album.'+args.get('key','')) or '{}')
    entries,nxt = fetch(action,**args)
    args.pop('album_info',None)
    if action=='made':
        # Skip empty pages of user playlists, bounding requests in large libraries.
        for _ in range(4):
            if entries or not nxt:
                break
            args.update(nxt)
            entries,nxt=fetch(action,**args)
    if entries:
        plugin.setContent(handle,{'track':'songs','album':'albums','artist':'artists'}.get(entries[0][0],'files'))
    tracks = [(tid,name,sub,meta) for kind,tid,name,sub,meta in entries if kind=='track']
    if tracks:
        slot = (int(window.getProperty(PROP+'.slot') or 0)+1)%32
        window.setProperty(PROP+'.slot',str(slot))
        window.setProperty(PROP+'.page.'+str(slot),json.dumps(tracks))
    for index,(kind,tid,name,sub,meta) in enumerate(entries):
        li = item(name,kind,sub,meta['art'])
        if kind=='album':
            info=dict(name=name,release_date=str(meta['year'] or ''),artists=[dict(name=sub)],
                      images=[dict(url=meta['art'])])
            window.setProperty(PROP+'.album.'+tid,json.dumps(info))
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
    if action=='seekmode':
        live = read('live')!=b'1'
        save('live',b'1' if live else b'0')
        dialog.ok(title,('Live stream' if live else 'Seekable playback')+' enabled for the next queue.')
        xbmc.executebuiltin('Container.Refresh')
        return
    if action=='stop':
        window.setProperty(PROP,'stop')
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
    if window.getProperty(PROP+'.busy'):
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
        rows=json.loads(window.getProperty(PROP+'.page.'+args['slot']) or '[]')
        if not 0<=index<len(rows) or rows[index][0]!=args['key']:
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
    if time.time()-float(window.getProperty(PROP+'.alive') or 0)>6:
        raise Problem('The playback service is offline. Restart Kodi.')
    token=secrets.token_hex(12)
    reply=PROP+'.response.'+token
    window.setProperty(PROP,json.dumps([index,rows,token]))
    monitor=xbmc.Monitor()
    for _ in range(200):
        path=window.getProperty(reply)
        if path:
            window.clearProperty(reply)
            if not path.startswith('http://127.0.0.1:'):
                raise Problem(path)
            from shared import audio_item
            return audio_item(path,rows[index])
        if monitor.waitForAbort(.05):
            return None
    raise Problem('No response from the playback service.')

playable=action in ('play','start')
listing=action not in dict(controls) and not playable
success=False
resolved=None
try:
    if playable:
        resolved=resolve()
    elif listing:
        success=directory() is not False
    else:
        control()
except Problem as exc:
    dialog.ok(title,str(exc))
except LookupError as exc:
    dialog.ok(title,'CABLE Output was not found.' if action=='check' else 'Invalid response: '+type(exc).__name__)
except Exception as exc:
    dialog.ok(title,'Operation failed (%s).'%type(exc).__name__)
finally:
    if playable:
        plugin.setResolvedUrl(handle,resolved is not None,resolved if resolved is not None else gui.ListItem())
    elif handle>=0:
        plugin.endOfDirectory(handle,succeeded=success,cacheToDisc=False)
