"""Persistent, per-login cache of parsed catalog pages. Never store OAuth data."""
from contextlib import closing
import json
import os
import time
try:
    import sqlite3
except ImportError:
    sqlite3=None

from shared import ROOT
from lionlog import event,failed

TTL=7*24*60*60
DB=os.path.join(ROOT,'lists.sqlite3')


def cached(scope,kind,params,load):
    if not scope or sqlite3 is None:
        return load()
    key=json.dumps([scope,kind,params],sort_keys=True,separators=(',',':'),ensure_ascii=False)
    now=int(time.time())
    try:
        with closing(sqlite3.connect(DB,timeout=.4)) as db:
            db.execute('CREATE TABLE IF NOT EXISTS pages (key TEXT PRIMARY KEY, saved INTEGER, payload TEXT)')
            db.execute('CREATE INDEX IF NOT EXISTS pages_saved ON pages(saved)')
            row=db.execute('SELECT saved,payload FROM pages WHERE key=?',(key,)).fetchone()
        if row and 0<=now-row[0]<TTL:
            records,nxt=json.loads(row[1])
            if isinstance(records,list) and isinstance(nxt,dict):
                event('lists.hit',kind=kind,count=len(records))
                return records,nxt
    except (sqlite3.Error,ValueError,TypeError) as exc:
        failed('lists.read_failed',exc)
    records,nxt=load()
    if records:
        try:
            with closing(sqlite3.connect(DB,timeout=.4)) as db,db:
                db.execute('DELETE FROM pages WHERE saved<=? OR saved>?',(now-TTL,now))
                db.execute('INSERT OR REPLACE INTO pages VALUES (?,?,?)',
                           (key,now,json.dumps([records,nxt],ensure_ascii=False)))
            event('lists.saved',kind=kind,count=len(records))
        except sqlite3.Error as exc:
            failed('lists.write_failed',exc)
    return records,nxt
