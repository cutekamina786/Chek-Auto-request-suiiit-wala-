import asyncio

# Python 3.12+/3.14 safe: event loop pehle hi bana lo, pyrogram import se pehle
loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)

import io, re, time, html, datetime, logging, threading, urllib.request
from os import environ as env, path
from flask import Flask
from pyrogram import Client, filters, idle, raw
from pyrogram.enums import ParseMode, ChatMemberStatus, ChatType
from pyrogram.errors import (
    InputUserDeactivated, FloodWait, UserIsBlocked, PeerIdInvalid, UserAlreadyParticipant, BadRequest
)
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from motor.motor_asyncio import AsyncIOMotorClient
from user_db import UserDB

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("AutoAcceptBot")


# ───────────────────────── CONFIG ─────────────────────────
def need(name):
    value = env.get(name)
    if not value:
        raise SystemExit(f"❌ Environment variable missing: {name}")
    return value


API_ID = int(need('API_ID'))
API_HASH = need('API_HASH')
BOT_TOKEN = need('BOT_TOKEN')
DB_URL = need('DB_URL')
ADMINS = [int(x) for x in re.split(r"[,\s]+", need('ADMINS')) if x]   # multiple admins: "123 456"
PORT = int(env.get('PORT', 8080))

UPDATES_URL = env.get('UPDATES_URL', 'https://t.me/TeamNawaab')
SUPPORT_URL = env.get('SUPPORT_URL', 'https://t.me/NawaabContactBot')
BROADCAST_CONCURRENCY = int(env.get('BROADCAST_CONCURRENCY', 20))

START_TEXT = (
    "Hai {user} 👋\n\n"
    "I am <b>Auto Request Accept Bot</b> — I accept join requests instantly and "
    "welcome every new member in DM.\n\n"
    "Add me as admin in your channel/group to use me 👇"
)
ACCEPTED_TEXT = env.get(
    'ACCEPTED_TEXT',
    "Hey {user} 👋\n\nYour request to join <b>{chat}</b> is accepted ✅\n\n{details}"
)
WELCOME_TEXT = env.get(
    'WELCOME_TEXT',
    "Welcome {user} 🎉\n\nYou just joined <b>{chat}</b>.\n\n{details}"
)

Dbclient = AsyncIOMotorClient(DB_URL, serverSelectionTimeoutMS=10000)
Cluster = Dbclient['Cluster0']
Data = Cluster['users']
USERS_JSON = env.get('USERS_JSON') or path.join(path.dirname(path.abspath(__file__)), 'users.json')
DB = UserDB(Data, USERS_JSON)

Bot = Client(
    name='AutoAcceptBot', api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN,
    in_memory=True, sleep_threshold=30
)
BOT_USERNAME = ""


# ───────────────────────── FLASK (Render web service) ─────────────────────────
web = Flask(__name__)
logging.getLogger('werkzeug').setLevel(logging.ERROR)


@web.route('/')
def home():
    return "Auto Request Accept Bot is running ✅"


@web.route('/health')
def health():
    return {"status": "ok"}, 200


def run_web():
    web.run(host='0.0.0.0', port=PORT, threaded=True, use_reloader=False)


def keep_alive():
    """Render free web service ko sone se bachane ke liye self-ping (har 10 min)."""
    url = env.get('PING_URL') or env.get('RENDER_EXTERNAL_URL')
    if not url:
        return
    while True:
        time.sleep(600)
        try:
            urllib.request.urlopen(url, timeout=15).read()
        except Exception as e:
            log.warning(f"self-ping failed: {e}")


threading.Thread(target=run_web, daemon=True).start()
threading.Thread(target=keep_alive, daemon=True).start()


# ───────────────────────── HELPERS ─────────────────────────
_TASKS = set()


def spawn(coro):
    """Background task (handler ko block kiye bina)."""
    t = asyncio.create_task(coro)
    _TASKS.add(t)
    t.add_done_callback(_TASKS.discard)
    return t


_seen = {}


def first_time(chat_id, user_id, ttl=90):
    """Same join pe double DM na jaaye (join request + member update + service msg)."""
    now = time.time()
    if len(_seen) > 5000:
        for k in [k for k, v in _seen.items() if now - v > ttl]:
            _seen.pop(k, None)
    key = (chat_id, user_id)
    if now - _seen.get(key, 0) < ttl:
        return False
    _seen[key] = now
    return True


def mention(user):
    name = html.escape(user.first_name or "User")
    return f'<a href="tg://user?id={user.id}">{name}</a>'


def full_name(user):
    name = " ".join(filter(None, [user.first_name, user.last_name]))
    return " ".join(name.split())   # newline/extra space hata do


def active_username(user):
    if user.username:
        return user.username
    for item in getattr(user, "usernames", None) or []:   # collectible usernames
        if item.active:
            return item.username
    return ""


async def add_user(user, started=False):
    await DB.save(user.id, full_name(user), active_username(user), started)


async def fetch_users(c, ids):
    """Telegram se latest name/username. Jo na mile wo skip."""
    for _ in range(2):
        try:
            result = await c.invoke(raw.functions.users.GetUsers(
                id=[raw.types.InputUser(user_id=i, access_hash=0) for i in ids]
            ))
            return [u for u in result if isinstance(u, raw.types.User)]
        except FloodWait as e:
            if e.value > 60:
                break
            await asyncio.sleep(e.value)
        except BadRequest:
            if len(ids) == 1:
                break
            half = len(ids) // 2   # ek galat id se poora batch fail na ho
            return await fetch_users(c, ids[:half]) + await fetch_users(c, ids[half:])
        except Exception as e:
            log.warning(f"user fetch failed: {e}")
            break
    return []


async def refresh_names(c):
    ids = list(DB.users)
    for i in range(0, len(ids), 200):
        for u in await fetch_users(c, ids[i:i + 200]):
            rec = DB.users.get(u.id)
            if rec is None:
                continue
            name = "Deleted Account" if u.deleted else full_name(u)
            username = active_username(u)
            if rec.get("name") != name or rec.get("username", "") != username:
                rec.update(name=name, username=username, pending=True)
    await DB.push_pending()
    await DB.flush()


def users_report():
    lines = [f"Total Users: {len(DB.users)}", ""]
    for n, (uid, rec) in enumerate(list(DB.users.items()), 1):
        username = f"@{rec['username']}" if rec.get("username") else "N/A"
        lines += [
            f"{n}. Name: {rec.get('name') or 'N/A'}",
            f"   Username: {username}",
            f"   User ID: {uid}",
            "",
        ]
    return "\n".join(lines)


def main_buttons():
    rows = [[
        InlineKeyboardButton('Updates', url=UPDATES_URL),
        InlineKeyboardButton('Support', url=SUPPORT_URL),
    ]]
    if BOT_USERNAME:
        rows.append([
            InlineKeyboardButton('➕ Add to Channel', url=f'https://t.me/{BOT_USERNAME}?startchannel&admin=invite_users'),
            InlineKeyboardButton('➕ Add to Group', url=f'https://t.me/{BOT_USERNAME}?startgroup&admin=invite_users'),
        ])
    return InlineKeyboardMarkup(rows)


async def chat_details(c, chat):
    kind = {
        ChatType.CHANNEL: "Channel",
        ChatType.GROUP: "Group",
        ChatType.SUPERGROUP: "Group",
    }.get(chat.type, "Chat")
    lines = [f"📌 <b>About {html.escape(chat.title or 'this chat')}</b>", f"• Type: {kind}"]
    try:
        count = await c.get_chat_members_count(chat.id)
        lines.append(f"• Members: {count}")
    except Exception:
        pass
    if chat.username:
        lines.append(f"• Link: https://t.me/{chat.username}")
    lines.append("\n🤖 I accept join requests instantly and welcome new members. "
                 "Want the same in your channel/group? Add me as admin!")
    return "\n".join(lines)


async def send_dm(c, user, chat, accepted):
    template = ACCEPTED_TEXT if accepted else WELCOME_TEXT
    details = await chat_details(c, chat)
    try:
        text = template.format(user=mention(user), chat=html.escape(chat.title or "the chat"), details=details)
    except Exception:
        text = f"Welcome {mention(user)} 🎉\n\n{details}"
    for _ in range(2):
        try:
            await c.send_message(user.id, text, parse_mode=ParseMode.HTML,
                                 disable_web_page_preview=True, reply_markup=main_buttons())
            return
        except FloodWait as e:
            await asyncio.sleep(e.value)
        except (UserIsBlocked, PeerIdInvalid, InputUserDeactivated):
            return   # user ne bot start nahi kiya / block kiya — DM possible nahi
        except Exception as e:
            log.warning(f"DM failed for {user.id}: {e}")
            return


async def after_join(c, user, chat, accepted):
    await asyncio.gather(add_user(user), send_dm(c, user, chat, accepted))


# ───────────────────────── HANDLERS ─────────────────────────
@Bot.on_message(filters.command("start") & filters.private)
async def start_handler(c, m):
    spawn(add_user(m.from_user, started=True))
    return await m.reply_text(
        START_TEXT.format(user=mention(m.from_user)),
        parse_mode=ParseMode.HTML, disable_web_page_preview=True, reply_markup=main_buttons()
    )


@Bot.on_message(filters.command("users") & filters.private & filters.user(ADMINS))
async def users_handler(c, m):
    sts = await m.reply_text("⏳ Users list bana raha hoon...")
    try:
        await DB.pull()          # MongoDB se live data
        await refresh_names(c)
        total = len(DB.users)
        if not total:
            return await sts.edit("Total Users: 0")
        started = sum(1 for r in DB.users.values() if r.get("started"))
        file = io.BytesIO(users_report().encode("utf-8"))
        file.name = "users.txt"
        await m.reply_document(
            file, file_name="users.txt",
            caption=f"📊 Total Users: {total}\n▶️ /start kiya (tracked): {started}"
        )
        await sts.delete()
    except Exception as e:
        log.exception("users command failed")
        await sts.edit(f"❌ Error: {e}", parse_mode=ParseMode.DISABLED)


@Bot.on_message(filters.command("broadcast") & filters.user(ADMINS))
async def broadcast(c, m):
    b_msg = m.reply_to_message
    if not b_msg:
        return await m.reply_text("Kisi message ko reply karke /broadcast bhejo.")

    sts = await m.reply_text("Broadcasting your messages...")
    await DB.pull()
    ids = list(DB.users)
    total = len(ids)
    stats = {'done': 0, 'success': 0, 'failed': 0}
    sem = asyncio.Semaphore(BROADCAST_CONCURRENCY)
    start_time = time.time()

    async def send(uid):
        ok = False
        async with sem:
            for _ in range(2):
                try:
                    await b_msg.copy(chat_id=uid)
                    ok = True
                    break
                except FloodWait as e:
                    await asyncio.sleep(e.value)
                except (InputUserDeactivated, PeerIdInvalid):
                    await DB.delete(uid)
                    break
                except UserIsBlocked:
                    break
                except Exception:
                    break
        stats['success' if ok else 'failed'] += 1
        stats['done'] += 1

    for i in range(0, total, 200):
        await asyncio.gather(*(send(u) for u in ids[i:i + 200]))
        try:
            await sts.edit(
                f"Broadcast in progress:\n\nTotal Users {total}\nCompleted: {stats['done']} / {total}\n"
                f"Success: {stats['success']}\nFailed: {stats['failed']}"
            )
        except Exception:
            pass

    time_taken = datetime.timedelta(seconds=int(time.time() - start_time))
    try:
        await sts.delete()
    except Exception:
        pass
    await m.reply_text(
        f"Broadcast Completed:\nCompleted in {time_taken}.\n\nTotal Users {total}\n"
        f"Completed: {stats['done']} / {total}\nSuccess: {stats['success']}\nFailed: {stats['failed']}",
        quote=True
    )


@Bot.on_chat_join_request()
async def req_accept(c, m):
    user, chat = m.from_user, m.chat
    first_time(chat.id, user.id)        # is join pe dobara welcome na bheje
    try:
        await c.approve_chat_join_request(chat.id, user.id)
    except UserAlreadyParticipant:
        pass
    except Exception as e:
        log.error(f"approve failed ({chat.id}/{user.id}): {e}")
        return
    spawn(after_join(c, user, chat, accepted=True))   # DM background me, approve pehle


@Bot.on_chat_member_updated()
async def member_joined(c, u):
    """Channel/Group me jaha bot admin hai, naya member join kare to DM welcome."""
    if u.chat.type not in (ChatType.CHANNEL, ChatType.GROUP, ChatType.SUPERGROUP):
        return
    new, old = u.new_chat_member, u.old_chat_member
    if not new or not new.user or new.user.is_bot or new.status != ChatMemberStatus.MEMBER:
        return
    if old and old.status not in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED):
        return
    if first_time(u.chat.id, new.user.id):
        spawn(after_join(c, new.user, u.chat, accepted=False))


@Bot.on_message(filters.new_chat_members & filters.group)
async def group_joined(c, m):
    for user in m.new_chat_members:
        if user.is_bot:
            continue
        if first_time(m.chat.id, user.id):
            spawn(after_join(c, user, m.chat, accepted=False))


# ───────────────────────── RUN ─────────────────────────
async def main():
    global BOT_USERNAME
    try:
        await Data.create_index('id', unique=True)
    except Exception as e:
        log.warning(f"index skipped: {e}")
    await DB.start()
    spawn(DB.sync_loop())
    await Bot.start()
    BOT_USERNAME = (await Bot.get_me()).username or ""
    log.info(f"Bot started as @{BOT_USERNAME} | Flask on port {PORT}")
    await idle()
    await Bot.stop()
    await DB.push_pending()
    await DB.flush()


if __name__ == "__main__":
    loop.run_until_complete(main())
