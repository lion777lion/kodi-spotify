"""Preserve Kodi playlist order and initialize native playback modes."""
import xbmc
from lionlog import event


def initial_modes():
    repeat='off'
    if xbmc.getCondVisibility('Playlist.IsRepeatOne'):
        repeat='one'
    elif xbmc.getCondVisibility('Playlist.IsRepeatAll'):
        repeat='all'
    return {'repeat':repeat,'shuffled':xbmc.getCondVisibility('Playlist.IsRandom')}


def extend_playlist(playlist,stream,index,rows,watch,audio_item):
    watch.mark('playlist.inspect')
    size=playlist.size()
    pos=playlist.getposition()
    event('playlist.inspect',size=size,position=pos,selected=index)
    # Kodi already opened the resolved URL. Never replay it here.
    # Preserve Kodi-managed queues and extend only this single item.
    if size==1 and pos==0:
        watch.mark('playlist.extend')
        for j in range(index+1,len(rows)):
            playlist.add(stream.urls[j],audio_item(stream.urls[j],rows[j]))
        for j in reversed(range(index)):
            playlist.add(stream.urls[j],audio_item(stream.urls[j],rows[j]),0)
        event('playlist.extended',size=playlist.size(),position=playlist.getposition())
    elif size==0:
        watch.mark('playlist.populate')
        for path,row in zip(stream.urls,rows):
            playlist.add(path,audio_item(path,row))
        event('playlist.populated',size=playlist.size(),position=playlist.getposition())
    else:
        event('playlist.preserved',size=size,position=pos)
        return size==len(rows) and pos==index
    return True
