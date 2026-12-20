import os
import sys
import time
import xbmc
import xbmcgui as gui
import xbmcplugin as plugin
from shared import *

handle = int(sys.argv[1])
action = sys.argv[2].lstrip('?')
dialog = gui.Dialog()
window = gui.Window(10000)
title = 'Lion Stream'

def menu():
    plugin.addDirectoryItem(handle,sys.argv[0]+"?liked=0",gui.ListItem(label="Избранные треки"),True)
    plugin.addDirectoryItem(handle,sys.argv[0]+"?web",gui.ListItem(label="Войти в Spotify Web API"),False)
    for key, label in [('setup','Выбрать soloist.exe и ввести ключ'),
                       ('pair','Сопряжение через Spotify Connect'),
                       ('check','Проверить VB-CABLE'),
                       ('play','Запустить трек по ссылке или URI'),
                       ('stop','Остановить воспроизведение')]:
        plugin.addDirectoryItem(handle, sys.argv[0]+'?'+key, gui.ListItem(label=label), False)
    plugin.endOfDirectory(handle, cacheToDisc=False)

def run():
    if action == 'stop':
        window.setProperty(PROP, 'stop')
        return
    if action == 'check':
        from cable import device
        dialog.ok(title, device()[1] + ' найден. Маршрут звука проверяется при запуске трека.')
        return
    if window.getProperty(PROP+'.busy'):
        dialog.ok(title, 'Сначала останови текущий тест.')
        return
    if action == 'setup':
        exe = dialog.browseSingle(1, 'Выбери официальный soloist.exe', 'files', '.exe')
        if not exe:
            return
        if os.path.basename(exe).lower() != 'soloist.exe' or not os.path.isfile(exe):
            dialog.ok(title, 'Нужен локальный файл soloist.exe.')
            return
        key = dialog.input('Личный API-ключ Soloist', type=gui.INPUT_ALPHANUM, option=gui.ALPHANUM_HIDE_INPUT).strip()
        if key:
            save('key.bin', protect(key.encode()))
            save('exe', exe.encode())
            dialog.ok(title, 'Ключ сохранён для текущего пользователя Windows. Теперь выполни сопряжение.')
        return
    if not read('key.bin') or not os.path.isfile(read('exe').decode()):
        dialog.ok(title, 'Сначала выбери soloist.exe и введи ключ.')
        return
    if action == 'pair':
        if not dialog.yesno(title, 'Начать сопряжение? Повторное сопряжение заменит сохранённый сеанс.'):
            return
        progress = gui.DialogProgress()
        progress.create(title, 'В Spotify на той же сети выбери устройство Lion Kodi.')
        proc = None
        try:
            proc = launch()
            monitor = xbmc.Monitor()
            for i in range(900):
                if proc.poll() is not None:
                    break
                if progress.iscanceled() or monitor.waitForAbort(0.2):
                    return
                progress.update(i//9)
            code = proc.poll()
        finally:
            stop(proc)
            progress.close()
        dialog.ok(title, 'Сопряжение завершено.' if code == 0 else
                  ('Время ожидания истекло.' if code is None else error(code)))
    elif action == 'play':
        if time.time()-float(window.getProperty(PROP+'.alive') or 0)>6:
            dialog.ok(title, 'Служба не запущена. Перезапусти Kodi.')
            return
        value = dialog.input('Ссылка Spotify или spotify:track:…', read('track').decode())
        if not value:
            return
        tid = track_id(value)
        if not tid:
            dialog.ok(title, 'Нужна полная ссылка open.spotify.com/track/… или URI трека.')
            return
        save('track', ('spotify:track:'+tid).encode())
        window.setProperty(PROP, tid)

if not action:
    menu()
elif action == "web" or action.startswith(("liked=","start=")):
    from favorites import handle_action
    handle_action(handle,sys.argv[0],action,window)
else:
    try:
        run()
    except LookupError:
        dialog.ok(title, 'Не найден CABLE Output (VB-Audio Virtual Cable).')
    except Exception as exc:
        dialog.ok(title, 'Ошибка настройки (%s). Проверь путь и ключ.' % type(exc).__name__)
    finally:
        plugin.endOfDirectory(handle, succeeded=False)
