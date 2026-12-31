"""User storage: MongoDB (primary) + users.json (local mirror / fallback)."""
import asyncio
import json
import logging
import os

from pymongo import UpdateOne

log = logging.getLogger("AutoAcceptBot")


def _query(uid):
    # purane records me id string bhi ho sakti hai
    return {'id': {'$in': [uid, str(uid)]}}


def _update(uid, rec):
    fields = {'id': uid}
    for key in ('name', 'username', 'started', 'status'):
        if rec.get(key):
            fields[key] = rec[key]
    # username hata diya ho to DB se bhi saaf ho
    if rec.get('name') and not rec.get('username'):
        fields['username'] = ''
    return {'$set': fields}


class UserDB:
    def __init__(self, collection, path):
        self.col = collection
        self.path = path
        self.users = {}          # {user_id: {name, username, started, pending}}
        self._dirty = False
        self._lock = asyncio.Lock()
        self._load()

    # ───── JSON ─────
    def _load(self):
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, encoding='utf-8') as f:
                self.users = {int(k): v for k, v in json.load(f).items()}
        except Exception as e:
            log.error(f"users.json read error: {e}")
            try:
                os.replace(self.path, self.path + '.bad')   # kharab file ka backup
            except OSError:
                pass

    def _write(self, text):
        tmp = self.path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(text)
        os.replace(tmp, self.path)   # atomic: aadhi file kabhi nahi banegi

    async def flush(self):
        async with self._lock:
            if not self._dirty:
                return
            self._dirty = False
            try:
                text = json.dumps(self.users, ensure_ascii=False)
                await asyncio.to_thread(self._write, text)
            except Exception as e:
                self._dirty = True
                log.error(f"users.json write error: {e}")

    # ───── MongoDB ─────
    async def pull(self):
        """MongoDB ka data cache me merge karo. Fail ho to False (JSON se kaam chalega)."""
        try:
            found = set()
            async for doc in self.col.find({}, {'_id': 0}):
                try:
                    uid = int(doc['id'])
                except (KeyError, TypeError, ValueError):
                    continue
                found.add(uid)
                rec = self.users.setdefault(uid, {})
                if not rec.get('pending'):
                    for key in ('name', 'username', 'status'):
                        if key in doc:
                            rec[key] = doc[key]
                if doc.get('started'):
                    rec['started'] = True
            self._dirty = True
            return found
        except Exception as e:
            log.error(f"DB read error: {e}")
            return False

    async def push_pending(self):
        pending = [(uid, rec) for uid, rec in self.users.items() if rec.get('pending')]
        for i in range(0, len(pending), 500):
            chunk = pending[i:i + 500]
            before = [dict(rec) for _, rec in chunk]
            try:
                await self.col.bulk_write(
                    [UpdateOne(_query(u), _update(u, r), upsert=True) for u, r in chunk],
                    ordered=False
                )
            except Exception as e:
                log.error(f"DB sync error: {e}")
                return
            for (_, rec), old in zip(chunk, before):
                if rec == old:          # beech me badla ho to agli baar sync
                    rec.pop('pending', None)
            self._dirty = True

    async def start(self):
        found = await self.pull()
        if found is not False:
            # jo sirf JSON me hain unko MongoDB me wapas daalo
            for uid, rec in self.users.items():
                if uid not in found:
                    rec['pending'] = True
            await self.push_pending()
        await self.flush()

    async def sync_loop(self):
        tick = 0
        while True:
            await asyncio.sleep(5)
            tick += 1
            if tick % 12 == 0:      # har 60 sec pending users retry
                await self.push_pending()
            await self.flush()

    # ───── Operations ─────
    async def save(self, uid, name=None, username=None, started=False):
        rec = self.users.setdefault(uid, {})
        if name is not None:
            rec['name'] = name
            rec['username'] = username or ''
        if started:
            rec['started'] = True
            rec['status'] = 'ok'
        rec['pending'] = True
        self._dirty = True
        snapshot = dict(rec)
        try:
            await self.col.update_one(_query(uid), _update(uid, rec), upsert=True)
        except Exception as e:
            log.error(f"DB save error: {e}")   # pending rahega, baad me retry
            return
        if rec == snapshot:
            rec.pop('pending', None)

    def set_status(self, uid, status):
        """Last broadcast ka result (push_pending se MongoDB me jaata hai)."""
        rec = self.users.get(uid)
        if rec is not None and rec.get('status') != status:
            rec.update(status=status, pending=True)
            self._dirty = True

    async def delete(self, uid):
        self.users.pop(uid, None)
        self._dirty = True
        try:
            await self.col.delete_many(_query(uid))
        except Exception as e:
            log.error(f"DB delete error: {e}")
