import xbmcaddon


def setting(key):
    try:
        return xbmcaddon.Addon('plugin.audio.lionstream').getSetting(key) or ''
    except (RuntimeError, AttributeError):
        return ''


def flag(key):
    return setting(key) != 'false'


def cache_size():
    try:
        return max(100,min(65536,int(setting('cache_mb'))))
    except ValueError:
        return 512
