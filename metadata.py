"""Small serializable track records for Kodi directories, resolutions and queues."""
def names(obj):
    return ', '.join(a['name'] for a in obj.get('artists') or [] if a and a.get('name'))

def best_image(images):
    ranks={'small':1,'default':2,'large':3,'xlarge':4}
    choices=[]
    for image in images or ():
        if not isinstance(image,dict) or not str(image.get('url') or '').startswith('https://'):
            continue
        dimensions=[image.get(k) for k in ('width','height')]
        pixels=min((n for n in dimensions if isinstance(n,int) and n>0),default=0)
        rank=ranks.get(str(image.get('size')).lower(),0)
        choices.append((pixels,rank,image['url']))
    pixels,rank,url=max(choices,key=lambda c:c[:2],default=(0,0,''))
    return dict(art=url,art_pixels=pixels,art_rank=rank)


def merge_cover(current,candidate):
    # A symbolic Soloist size cannot establish a higher resolution than Web API pixels.
    if not candidate.get('art'):
        return current
    if current.get('art'):
        a,b=current.get('art_pixels',0),candidate.get('art_pixels',0)
        if not (a and b and b>a) and not (not a and not b and
                0<current.get('art_rank',0)<candidate.get('art_rank',0)):
            return current
    return {**current,**candidate}


def details(obj, album=None):
    album = album or obj.get('album') or {}
    images = obj.get('images') or album.get('images') or [{}]
    date = str(album.get('release_date') or '')
    return dict(**best_image(images),album=album.get('name') or '',
                album_artist=names(album),year=int(date[:4]) if date[:4].isdigit() else 0,
                duration=int(obj.get('duration_ms') or 0),number=int(obj.get('track_number') or 0),
                disc=int(obj.get('disc_number') or 0))

def apply(item,row):
    _,name,artist = row[:3]
    meta = row[3] if len(row)>3 else {}
    tag = item.getMusicInfoTag()
    tag.setTitle(name)
    if artist:
        tag.setArtist(artist)
    image = meta.get('art')
    if image:
        item.setArt(dict(thumb=image,poster=image,icon=image))
    seconds = (meta.get('duration',0)+500)//1000
    for setter,value in [('setAlbum',meta.get('album')),('setAlbumArtist',meta.get('album_artist')),
                         ('setYear',meta.get('year')),('setDuration',seconds),
                         ('setTrack',meta.get('number')),('setDisc',meta.get('disc'))]:
        if value and hasattr(tag,setter):
            getattr(tag,setter)(value)
    fields = [artist,meta.get('album'),str(meta.get('year') or ''),
              '%d:%02d'%divmod(seconds,60) if seconds else '']
    summary=' • '.join(x for x in fields if x)
    if summary:
        tag.setComment(summary)
        item.setProperty('description',summary)
