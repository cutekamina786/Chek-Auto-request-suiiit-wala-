"""Advanced broadcast: album support, rate limit, FloodWait retry, cancel, fail report."""
import asyncio
import datetime
import io
import logging
import random
import time
from collections import Counter

from pyrogram import raw
from pyrogram.enums import ParseMode
from pyrogram.errors import FloodWait, UserIsBlocked, PeerIdInvalid, InputUserDeactivated
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

log = logging.getLogger("AutoAcceptBot")

LABELS = {
    "ok": "✅ Success",
    "blocked": "🚫 Blocked / start nahi kiya",
    "unreachable": "📵 Unreachable (start nahi kiya)",
    "deleted": "🗑 Deleted account (DB se hataya)",
    "failed": "⚠️ Other error",
}


class Broadcaster:
    def __init__(self, db, rate=20, workers=10):
        self.db = db
        self.gap = 1 / max(rate, 1)      # 2 messages ke beech ka time
        self.workers = max(workers, 1)
        self.running = False
        self.cancelled = False
        self._next = 0.0

    async def _slot(self, cost):
        """Global speed limit (Telegram flood se bachne ke liye)."""
        now = time.monotonic()
        at = max(now, self._next)
        self._next = at + self.gap * cost
        if at > now:
            await asyncio.sleep(at - now)

    async def _deliver(self, c, msg, album, uid):
        if not album:
            await msg.copy(chat_id=uid)
            return
        # poora album ek saath, bina "forwarded from" ke
        await c.invoke(raw.functions.messages.ForwardMessages(
            from_peer=await c.resolve_peer(msg.chat.id),
            to_peer=await c.resolve_peer(uid),
            id=album,
            random_id=[random.getrandbits(63) for _ in album],
            drop_author=True,
        ))

    async def _send_one(self, c, msg, album, uid):
        """Return (status, reason)."""
        for _ in range(5):
            await self._slot(len(album) or 1)
            if self.cancelled:
                return None, ""
            try:
                await self._deliver(c, msg, album, uid)
                return "ok", ""
            except FloodWait as e:
                log.warning(f"broadcast FloodWait {e.value}s")
                self._next = max(self._next, time.monotonic() + e.value + 1)   # sab ruk jao
            except UserIsBlocked:
                return "blocked", "USER_IS_BLOCKED"
            except PeerIdInvalid:
                return "unreachable", "PEER_ID_INVALID"
            except InputUserDeactivated:
                return "deleted", "INPUT_USER_DEACTIVATED"
            except Exception as e:
                reason = getattr(e, "ID", None) or type(e).__name__
                log.warning(f"broadcast failed for {uid}: {e}")
                return "failed", str(reason)
        return "failed", "FLOOD_WAIT"

    async def run(self, c, m):
        """self.running True karke hi call karo."""
        sts = None
        try:
            sts = await m.reply_text("⏳ Broadcast ki taiyari...")
            await self._run(c, m, sts)
        except Exception as e:
            log.exception("broadcast crashed")
            await m.reply_text(f"❌ Broadcast error: {e}", parse_mode=ParseMode.DISABLED)
        finally:
            self.running = False

    async def _run(self, c, m, sts):
        msg = m.reply_to_message
        album = []
        if msg.media_group_id:
            album = [x.id for x in await c.get_media_group(msg.chat.id, msg.id)]

        # pehle admin ko test copy: message hi kharab ho to sabko try na karein
        try:
            await self._deliver(c, msg, album, m.chat.id)
        except Exception as e:
            await sts.edit(f"❌ Ye message broadcast nahi ho sakta:\n{e}", parse_mode=ParseMode.DISABLED)
            return

        await self.db.pull()
        ids = list(self.db.users)
        total = len(ids)
        counts = Counter()
        reasons = Counter()
        failures = []
        queue = iter(ids)
        started_at = time.time()
        cancel_btn = InlineKeyboardMarkup([[InlineKeyboardButton("✖️ Cancel", callback_data="bc_cancel")]])

        def summary(title):
            done = sum(counts.values())
            lines = [title, "", f"Total Users: {total}", f"Completed: {done} / {total}"]
            lines += [f"{label}: {counts[key]}" for key, label in LABELS.items()]
            return "\n".join(lines)

        async def worker():
            for uid in queue:            # sab workers ek hi iterator share karte hain
                if self.cancelled:
                    return
                status, reason = await self._send_one(c, msg, album, uid)
                if status is None:
                    return
                counts[status] += 1
                if status != "ok":
                    rec = self.db.users.get(uid, {})
                    failures.append((uid, rec.get("name") or "N/A", rec.get("username"), reason))
                    reasons[reason] += 1
                if status == "deleted":
                    await self.db.delete(uid)
                else:
                    self.db.set_status(uid, status)

        async def progress():
            while True:
                try:
                    await sts.edit(summary("📣 Broadcast chal raha hai..."), reply_markup=cancel_btn)
                except Exception:
                    pass
                await asyncio.sleep(5)
                await self.db.push_pending()   # status beech beech me save

        ticker = asyncio.create_task(progress())
        try:
            await asyncio.gather(*(worker() for _ in range(self.workers)))
        finally:
            ticker.cancel()
            await asyncio.gather(ticker, return_exceptions=True)
            await self.db.push_pending()
            await self.db.flush()

        taken = datetime.timedelta(seconds=int(time.time() - started_at))
        title = "🛑 Broadcast Cancelled" if self.cancelled else "✅ Broadcast Completed"
        text = summary(f"{title} ({taken})")
        if reasons:
            text += "\n\nReasons:\n" + "\n".join(f"• {r}: {n}" for r, n in reasons.most_common(8))
        try:
            await sts.delete()
        except Exception:
            pass
        await m.reply_text(text, parse_mode=ParseMode.DISABLED, quote=True)

        if failures:
            rows = [f"Failed Users: {len(failures)}", ""]
            for n, (uid, name, username, reason) in enumerate(failures, 1):
                rows += [f"{n}. Name: {name}",
                         f"   Username: {'@' + username if username else 'N/A'}",
                         f"   User ID: {uid}",
                         f"   Reason: {reason}", ""]
            file = io.BytesIO("\n".join(rows).encode("utf-8"))
            file.name = "failed.txt"
            await m.reply_document(file, file_name="failed.txt", caption=f"❌ Failed: {len(failures)}")
