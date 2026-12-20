import json
import time
import os
import xbmc
import xbmcgui as gui
import xbmcplugin as plugin
from shared import PROP, read, track_id
from spotify_api import login, session, liked, PAGE, Problem

def handle_action(handle, base, action, window):
    dialog = gui.Dialog()
    title = 'Lion Stream'
    listing = action.startswith('liked=')
    success = False
    try:
        if action == 'web':
            client = dialog.input('Spotify Web API • Client ID',session().get('client','')).strip()
            if not client:
                return
            progress = gui.DialogProgress()
            progress.create(title,'Подтверди чтение медиатеки в браузере на этом ПК. Alt+Tab для перехода.')
            mon = xbmc.Monitor()
            def cancel(percent):
                progress.update(percent)
                return progress.iscanceled() or mon.abortRequested()
            try:
                ok = login(client,cancel)
            finally:
                progress.close()
            if ok:
                dialog.ok(title,'Вход выполнен. Открой «Избранные треки».')
        elif listing:
            offset = int(action.split('=')[1])
            rows, more = liked(offset)
            plugin.setContent(handle,'songs')
            plugin.addSortMethod(handle,plugin.SORT_METHOD_NONE)
            key = PROP+'.list.'+str(offset)
            window.setProperty(key,json.dumps(rows))
            for i,(tid,label) in enumerate(rows):
                item = gui.ListItem(label=label)
                item.getMusicInfoTag().setTitle(label)
                plugin.addDirectoryItem(handle,base+'?start=%d,%d,%s'%(offset,i,tid),item,False)
            if more:
                plugin.addDirectoryItem(handle,base+'?liked='+str(offset+PAGE),gui.ListItem(label='Следующие 50 →'),True)
            if not rows:
                dialog.ok(title,'Нет доступных треков на этой странице.')
            success = True
        else:
            offset, index, tid = action.split('=')[1].split(',')
            index = int(index)
            rows = json.loads(window.getProperty(PROP+'.list.'+offset) or '[]')
            if not 0 <= index < len(rows) or rows[index][0] != tid:
                raise Problem('Список изменился. Открой избранное заново.')
            if not read('key.bin') or not os.path.isfile(read('exe').decode()):
                raise Problem('Сначала настрой Soloist в главном меню.')
            if time.time()-float(window.getProperty(PROP+'.alive') or 0)>6:
                raise Problem('Служба не отвечает. Останови тест по ссылке или перезапусти Kodi.')
            window.setProperty(PROP,json.dumps([index,rows]))
    except Problem as exc:
        dialog.ok(title,str(exc))
    except Exception as exc:
        dialog.ok(title,'Ошибка Web API (%s)'%type(exc).__name__)
    finally:
        plugin.endOfDirectory(handle,succeeded=success,cacheToDisc=False)
