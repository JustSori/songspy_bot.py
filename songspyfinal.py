import os
import re
import glob
import json
import time
import html
import secrets
import asyncio
import logging
import sqlite3
import subprocess
import urllib.request
from urllib.parse import quote_plus
from threading import Thread, Lock
from http.server import BaseHTTPRequestHandler, HTTPServer
from datetime import datetime

from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup,
    ReplyParameters, LinkPreviewOptions,
    ReplyKeyboardMarkup, KeyboardButton
)
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    CallbackQueryHandler, ContextTypes, filters,
)
from shazamio import Shazam
try:
    from shazamio import Serialize
except Exception:
    Serialize = None

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_IDS = [int(x) for x in os.getenv("ADMIN_ID", "0").split(",") if x.strip().isdigit()]
FORCE_CHANNEL = os.getenv("FORCE_CHANNEL", "").strip()
BOT_NAME = os.getenv("BOT_NAME", "MusicYab")

MAX_BYTES = 49 * 1024 * 1024
PENDING_TTL = 1800
DIV = "━━━━━━━━━━━━━━━"

if not BOT_TOKEN or len(BOT_TOKEN) < 20:
    raise ValueError("BOT_TOKEN را در Environment ست کن")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
os.makedirs("temp", exist_ok=True)

con = sqlite3.connect("users.db", check_same_thread=False)
db_lock = Lock()
with db_lock:
    con.execute("CREATE TABLE IF NOT EXISTS users (user_id INTEGER PRIMARY KEY, username TEXT DEFAULT '', name TEXT DEFAULT '', lang TEXT DEFAULT 'fa', joined_at INTEGER DEFAULT 0, start_count INTEGER DEFAULT 0)")
    con.execute("CREATE TABLE IF NOT EXISTS history (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, title TEXT, artist TEXT, created INTEGER)")
    con.execute("CREATE TABLE IF NOT EXISTS feedback (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, ftype TEXT, text TEXT, rate INTEGER DEFAULT 0, created INTEGER)")
    con.execute("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, file_id TEXT, ftype TEXT)")
    con.execute("CREATE TABLE IF NOT EXISTS bans (user_id INTEGER PRIMARY KEY, reason TEXT)")
    con.commit()

pending = {}
timers = {}
support_wait = set()
feedback_wait = {}
broadcast_wait = set()
URL_RE = re.compile(r'https?://[^\s]+')

T = {
    "fa": {
        "welcome": "سلام {name} 👋\nبه <b>{bot}</b> خوش اومدی 🎧\n\n🎤 ویس بفرست تا تشخیص بدم\n🔎 اسم آهنگ بنویس تا بفرستم\n🔗 لینک بفرست تا دانلود کنم\n\n👇 از منوی پایین استفاده کن:",
        "help": "📖 <b>راهنما</b>\n\n🎧 <b>تشخیص:</b> ویس / آهنگ / ویدیو بفرست\n🔎 <b>جست‌وجو:</b> اسم آهنگ + خواننده بنویس\n📜 <b>تاریخچه:</b> ۱۰ آهنگ آخرت\n🌐 <b>زبان:</b> فارسی / انگلیسی\n💬 <b>پشتیبانی:</b> پیام بده به ادمین می‌رسه\n💡 <b>نظر:</b> پیشنهاد، انتقاد یا امتیاز بده\n\n👥 <b>در گروه:</b> بات رو اد کن، بعد منشنش کن یا روی پیامش ریپلای بزن.",
        "detect_hint": "یه ویس ۱۰ تا ۶۰ ثانیه‌ای بفرست 🎤",
        "search_hint": "اسم آهنگ + خواننده رو بفرست. مثال:\n<code>شادمهر خیالی نیست</code>",
        "listening": "🎧 دارم گوش می‌دم... ⏳",
        "searching": "🔍 دارم جست‌وجو می‌کنم... ⏳",
        "notfound": "😕 چیزی پیدا نکردم. واضح‌تر بفرست 🎧",
        "dl_fail": "⚠️ دانلود نشد، دوباره تلاش کن 🔄",
        "no_history": "📜 هنوز تاریخچه‌ای نداری. یه آهنگ بفرست 🎶",
        "history_title": "📜 تاریخچه‌ی تو",
        "history_hint": "روی اسم بزن تا دوباره بفرستم 👇",
        "support_ask": "پیامت رو بنویس تا به ادمین بفرستم 👇",
        "support_ok": "✅ پیامت به پشتیبانی رسید. زود جواب می‌دیم 🙏",
        "feedback_ask": "نظرت رو بنویس 👇\nمی‌تونی پیشنهاد، انتقاد یا امتیاز ۱ تا ۵ بدی.",
        "feedback_ok": "💌 ممنون! نظرت ثبت شد ✅",
        "lang_ok": "✅ زبان فارسی شد 🇮🇷",
        "need_join": "🔒 برای استفاده اول در کانال عضو شو 👇",
    },
    "en": {
        "welcome": "Hi {name} 👋\nWelcome to <b>{bot}</b> 🎧\n\n🎤 Send voice to recognize\n🔎 Type song name to download\n🔗 Send link to download\n\n👇 Use the menu:",
        "help": "📖 <b>Help</b>\n\n🎧 <b>Recognize:</b> send voice / audio / video\n🔎 <b>Search:</b> type song + artist\n📜 <b>History:</b> your last 10 songs\n🌐 <b>Language:</b> FA / EN\n💬 <b>Support:</b> message to admin\n💡 <b>Feedback:</b> suggestion or rate 1-5\n\n👥 <b>In groups:</b> add bot, then mention it or reply to it.",
        "detect_hint": "Send a 10-60s voice 🎤",
        "search_hint": "Send song + artist. Example:\n<code>Shadmehr Khiali Nist</code>",
        "listening": "🎧 Listening... ⏳",
        "searching": "🔍 Searching... ⏳",
        "notfound": "😕 Not found. Send a clearer part 🎧",
        "dl_fail": "⚠️ Download failed, try again 🔄",
        "no_history": "📜 No history yet. Send a song 🎶",
        "history_title": "📜 Your history",
        "history_hint": "Tap a name to resend 👇",
        "support_ask": "Write your message to admin 👇",
        "support_ok": "✅ Sent to support 🙏",
        "feedback_ask": "Write your feedback 👇\nSuggestion, criticism or rate 1-5.",
        "feedback_ok": "💌 Thanks! Saved ✅",
        "lang_ok": "✅ Language set to English 🇬🇧",
        "need_join": "🔒 Please join the channel first 👇",
    }
}

def get_lang(uid):
    try:
        with db_lock:
            r = con.execute("SELECT lang FROM users WHERE user_id=?", (uid,)).fetchone()
        return r[0] if r and r[0] in ("fa", "en") else "fa"
    except Exception:
        return "fa"

def set_lang(uid, lang):
    try:
        with db_lock:
            con.execute("UPDATE users SET lang=? WHERE user_id=?", (lang, uid))
            con.commit()
    except Exception:
        pass

def tr(uid, key):
    lang = get_lang(uid)
    return T.get(lang, T["fa"]).get(key, key)

def add_user(u, inc_start=False):
    if not u:
        return
    now = int(time.time())
    try:
        with db_lock:
            con.execute("INSERT OR IGNORE INTO users (user_id, username, name, lang, joined_at, start_count) VALUES (?,?,?,?,?,?)", (u.id, u.username or "", u.first_name or "", "fa", now, 0))
            if inc_start:
                con.execute("UPDATE users SET username=?, name=?, start_count=start_count+1 WHERE user_id=?", (u.username or "", u.first_name or "", u.id))
            else:
                con.execute("UPDATE users SET username=?, name=? WHERE user_id=?", (u.username or "", u.first_name or "", u.id))
            con.execute("UPDATE users SET joined_at=? WHERE user_id=? AND (joined_at IS NULL OR joined_at=0)", (now, u.id))
            con.commit()
    except Exception as e:
        logger.error(e)

def is_banned(uid):
    try:
        with db_lock:
            return con.execute("SELECT 1 FROM bans WHERE user_id=?", (uid,)).fetchone() is not None
    except Exception:
        return False

def log_history(uid, title, artist):
    try:
        with db_lock:
            con.execute("INSERT INTO history (user_id, title, artist, created) VALUES (?,?,?,?)", (uid, title or "", artist or "", int(time.time())))
            con.execute("DELETE FROM history WHERE user_id=? AND id NOT IN (SELECT id FROM history WHERE user_id=? ORDER BY id DESC LIMIT 10)", (uid, uid))
            con.commit()
    except Exception as e:
        logger.error(e)

def get_history(uid, limit=10):
    try:
        with db_lock:
            return con.execute("SELECT id, title, artist FROM history WHERE user_id=? ORDER BY id DESC LIMIT ?", (uid, limit)).fetchall()
    except Exception:
        return []

def add_feedback(uid, ftype, text, rate=0):
    try:
        with db_lock:
            con.execute("INSERT INTO feedback (user_id, ftype, text, rate, created) VALUES (?,?,?,?,?)", (uid, ftype, text, rate, int(time.time())))
            con.commit()
    except Exception as e:
        logger.error(e)

def cache_get(key):
    try:
        with db_lock:
            r = con.execute("SELECT file_id FROM cache WHERE key=?", (key,)).fetchone()
        return r[0] if r else None
    except Exception:
        return None

def cache_set(key, file_id):
    try:
        with db_lock:
            con.execute("INSERT OR REPLACE INTO cache (key, file_id, ftype) VALUES (?,?,?)", (key, file_id, "file"))
            con.commit()
    except Exception:
        pass

def cache_del(key):
    try:
        with db_lock:
            con.execute("DELETE FROM cache WHERE key=?", (key,))
            con.commit()
    except Exception:
        pass

def count_users():
    try:
        with db_lock:
            return con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    except Exception:
        return 0

def get_all_users():
    try:
        with db_lock:
            return [r[0] for r in con.execute("SELECT user_id FROM users").fetchall()]
    except Exception:
        return []

def get_users_page(page=0, per_page=10):
    try:
        with db_lock:
            return con.execute("SELECT user_id, username, name, lang, joined_at FROM users ORDER BY joined_at DESC LIMIT ? OFFSET ?", (per_page, page*per_page)).fetchall()
    except Exception:
        return []

def qp(msg):
    try:
        return {"reply_parameters": ReplyParameters(message_id=msg.message_id, allow_sending_without_reply=True)}
    except Exception:
        return {}

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)

def box(stage, body, footer=""):
    t = f"{stage}\n{DIV}\n<blockquote>{body}</blockquote>"
    if footer:
        t += f"\n{DIV}\n{footer}"
    return t

def new_token():
    return secrets.token_hex(4)

def rm(path):
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except Exception:
        pass

def cleanup_base(base):
    for x in glob.glob(f"temp/{base}.*"):
        rm(x)

def expire(key):
    timers.pop(key, None)
    pending.pop(key, None)

def register(key, data):
    pending[key] = data
    t = timers.pop(key, None)
    if t:
        try:
            t.cancel()
        except Exception:
            pass
    try:
        timers[key] = asyncio.get_running_loop().call_later(PENDING_TTL, expire, key)
    except Exception:
        pass

def run_cmd(cmd, timeout):
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout)
    except Exception as e:
        logger.error(e)

def yt_base():
    cmd = ["yt-dlp", "--socket-timeout", "20", "--retries", "3", "--concurrent-fragments", "4", "--no-check-certificate", "--geo-bypass", "--user-agent", "Mozilla/5.0"]
    if os.path.exists("cookies.txt"):
        cmd += ["--cookies", "cookies.txt"]
    return cmd

def download_song_file(query, base):
    os.makedirs("temp", exist_ok=True)
    tmpl = f"temp/{base}.%(ext)s"
    for src in ("ytsearch1", "scsearch1"):
        cmd = yt_base() + ["-x", "--audio-format", "mp3", "--audio-quality", "0", "--no-playlist", "--quiet", "--no-warnings", "--max-filesize", "48M", "-o", tmpl, f"{src}:{query}"]
        run_cmd(cmd, 120)
        for f in glob.glob(f"temp/{base}.*"):
            if f.endswith(".mp3") and os.path.exists(f) and os.path.getsize(f) > 0:
                return f
        cleanup_base(base)
    return ""

def download_audio_link(url, base):
    os.makedirs("temp", exist_ok=True)
    tmpl = f"temp/{base}.%(ext)s"
    cmd = yt_base() + ["-x", "--audio-format", "mp3", "--audio-quality", "0", "--no-playlist", "--quiet", "--no-warnings", "--max-filesize", "48M", "-o", tmpl, url]
    run_cmd(cmd, 180)
    cands = [c for c in glob.glob(f"temp/{base}.*") if not c.endswith((".part", ".json", ".ytdl", ".tmp"))]
    for f in cands:
        if f.endswith(".mp3") and os.path.getsize(f) > 0:
            return f
    return cands[0] if cands else ""

def http_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode())

def spotify_to_query(url):
    try:
        d = http_json(f"https://open.spotify.com/oembed?url={quote_plus(url)}")
        q = f"{d.get('title', '')} {d.get('author_name', '')}".strip()
        if len(q) >= 2:
            return q
    except Exception as e:
        logger.error(e)
    return ""

def fetch_lyrics(title, artist):
    try:
        d = http_json(f"https://lrclib.net/api/get?track_name={quote_plus(title)}&artist_name={quote_plus(artist)}")
        if d.get("plainLyrics"):
            return d["plainLyrics"]
    except Exception:
        pass
    try:
        arr = http_json(f"https://lrclib.net/api/search?q={quote_plus(f'{title} {artist}')}")
        for d in arr or []:
            if d.get("plainLyrics"):
                return d["plainLyrics"]
    except Exception:
        pass
    return ""

def fetch_cover_sync(url, dest, timeout=10):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r, open(dest, "wb") as f:
            f.write(r.read())
        return True
    except Exception:
        return False

def make_audio_thumb(cover_url, tag):
    if not cover_url:
        return None
    try:
        os.makedirs("temp", exist_ok=True)
        raw = f"temp/cov_{tag}.jpg"
        fixed = f"temp/cov_{tag}_th.jpg"
        if not fetch_cover_sync(cover_url, raw):
            return None
        cmd = ["ffmpeg", "-y", "-i", raw, "-vf", "scale=320:320:force_original_aspect_ratio=increase,crop=320:320", "-q:v", "9", fixed]
        run_cmd(cmd, 20)
        if os.path.exists(fixed) and 0 < os.path.getsize(fixed) < 200*1024:
            rm(raw)
            return fixed
        if os.path.exists(raw) and 0 < os.path.getsize(raw) < 200*1024:
            rm(fixed)
            return raw
        rm(raw)
        rm(fixed)
        return None
    except Exception:
        return None

def _cover_from_obj(t):
    try:
        if isinstance(t, dict):
            return ((t.get("images") or {}).get("coverart", "") or "")
        imgs = getattr(t, "images", None)
        if isinstance(imgs, dict):
            return imgs.get("coverart", "") or ""
        if imgs is not None:
            return getattr(imgs, "coverart", "") or ""
    except Exception:
        pass
    return ""

async def recognize(path):
    try:
        async with Shazam() as sh:
            if hasattr(sh, "recognize"):
                out = await sh.recognize(path)
            else:
                out = await sh.recognize_song(path)
        if Serialize is not None:
            try:
                s = Serialize.full_track(out)
                t = getattr(s, "track", None)
                if t and getattr(t, "title", None):
                    return {"title": getattr(t, "title", "نامشخص") or "نامشخص", "artist": getattr(t, "subtitle", "نامشخص") or "نامشخص", "cover": _cover_from_obj(t), "url": getattr(t, "url", "") or ""}
            except Exception as e:
                logger.error(e)
        if isinstance(out, dict) and out.get("track"):
            t = out["track"]
            return {"title": t.get("title", "نامشخص"), "artist": t.get("subtitle", "نامشخص"), "cover": (t.get("images") or {}).get("coverart", ""), "url": t.get("url", "")}
    except Exception as e:
        logger.error(f"recognize: {e}")
    return None

async def search_tracks(text, limit=6):
    out = []
    try:
        async with Shazam() as sh:
            if hasattr(sh, "search_tracks_via_itunes"):
                try:
                    tracks = await sh.search_tracks_via_itunes(text, limit=limit)
                except TypeError:
                    tracks = await sh.search_tracks_via_itunes(text)
                for t in (tracks or [])[:limit]:
                    if isinstance(t, dict):
                        title = t.get("title", "")
                        artist = t.get("subtitle", "") or t.get("artist", "")
                    else:
                        title = getattr(t, "title", "") or ""
                        artist = getattr(t, "subtitle", "") or getattr(t, "artist", "") or ""
                    if title:
                        out.append((title, artist))
                return out
            res = await sh.search_track(text, limit=limit)
            hits = (res or {}).get("tracks", {}).get("hits", [])
            for h in hits:
                d = h.get("heading", {}) or {}
                if d.get("title"):
                    out.append((d.get("title", ""), d.get("subtitle", "")))
    except Exception as e:
        logger.error(f"search: {e}")
    return out

def find_url(text):
    m = URL_RE.search(text or "")
    return m.group(0).strip().rstrip(').,]}"\'') if m else None

def get_main_menu(lang="fa"):
    if lang == "en":
        return ReplyKeyboardMarkup([
            [KeyboardButton("🎧 Detect")],
            [KeyboardButton("🔎 Search"), KeyboardButton("📜 History")],
            [KeyboardButton("📖 Help"), KeyboardButton("🌐 Language")],
            [KeyboardButton("💬 Support"), KeyboardButton("💡 Feedback")],
        ], resize_keyboard=True, is_persistent=True)
    return ReplyKeyboardMarkup([
        [KeyboardButton("🎧 تشخیص آهنگ")],
        [KeyboardButton("🔎 جست‌وجوی آهنگ"), KeyboardButton("📜 تاریخچه")],
        [KeyboardButton("📖 راهنما"), KeyboardButton("🌐 زبان / Language")],
        [KeyboardButton("💬 پشتیبانی"), KeyboardButton("💡 نظر / پیشنهاد")],
    ], resize_keyboard=True, is_persistent=True)

def get_lang_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🇮🇷 فارسی", callback_data="lang_fa"), InlineKeyboardButton("🇬🇧 English", callback_data="lang_en")]
    ])

def get_feedback_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💡 پیشنهاد", callback_data="fb_suggest"), InlineKeyboardButton("📝 انتقاد", callback_data="fb_critic")],
        [InlineKeyboardButton("⭐ امتیاز 5-1 (عدد بفرست)", callback_data="fb_rate")],
        [InlineKeyboardButton("◀️ بستن", callback_data="cancel")]
    ])

def get_admin_panel():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 آمار", callback_data="admin_stats")],
        [InlineKeyboardButton("👥 لیست کاربران", callback_data="admin_users:0")],
        [InlineKeyboardButton("📣 برادکست", callback_data="admin_broadcast")],
        [InlineKeyboardButton("◀️ بستن", callback_data="cancel")]
    ])

def build_caption(info, src_url, bot_username):
    t = html.escape(f"{info['title']} — {info['artist']}")
    name = html.escape(BOT_NAME)
    cap = f"🎧 <b>{t}</b>\n{DIV}\n🔵 <a href=\"https://t.me/{bot_username}\">{name}</a>"
    if src_url:
        cap += f" | <a href=\"{html.escape(src_url, quote=True)}\">source</a>"
    return cap

def song_markup(key, info):
    qenc = quote_plus(f"{info['title']} {info['artist']}")
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Google", url=f"https://www.google.com/search?q={qenc}"),
         InlineKeyboardButton("YouTube", url=f"https://music.youtube.com/search?q={qenc}"),
         InlineKeyboardButton("Spotify", url=f"https://open.spotify.com/search/{qenc}")],
        [InlineKeyboardButton("🔍 Artist", callback_data=f"ar:{key}")],
        [InlineKeyboardButton("🔤 Lyrics", callback_data=f"ly:{key}"), InlineKeyboardButton("❌ Wrong?", callback_data=f"wr:{key}")],
    ])

def audio_markup(key):
    return InlineKeyboardMarkup([[InlineKeyboardButton("🔤 Lyrics", callback_data=f"ly:{key}"), InlineKeyboardButton("🔍 Artist", callback_data=f"ar:{key}")]])

async def safe_delete(msg):
    try:
        await msg.delete()
    except Exception:
        pass

async def check_join(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not FORCE_CHANNEL:
        return True
    chat = update.effective_chat
    if chat and chat.type in ("group", "supergroup", "channel"):
        return True
    u = update.effective_user
    if not u:
        return True
    try:
        m = await context.bot.get_chat_member(FORCE_CHANNEL, u.id)
        if m.status in ("member", "administrator", "creator"):
            return True
    except Exception:
        return True
    lang = get_lang(u.id)
    ch = FORCE_CHANNEL.replace("@", "")
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔔 Channel", url=f"https://t.me/{ch}")],
        [InlineKeyboardButton("✅ عضو شدم", callback_data="check_join")]
    ])
    if update.effective_message:
        try:
            await update.effective_message.reply_text(box("🔵", html.escape(T[lang]["need_join"])), parse_mode="HTML", reply_markup=kb, **qp(update.effective_message))
        except Exception:
            pass
    return False

async def send_mp3_auto(chat_id, query, context, reply_to_msg, title=None, performer=None, markup=None, cover_url=None):
    raw_title = (title or query)[:60]
    raw_perf = performer or ""
    show = f"{raw_title} — {raw_perf}" if raw_perf else raw_title
    caption = f"🎧 <b>{html.escape(show)}</b>\n{DIV}\n🔵 @{context.bot.username}"
    ckey = f"mp3:{query.lower().strip()}"
    fid = cache_get(ckey)
    if fid:
        try:
            await context.bot.send_audio(chat_id, audio=fid, caption=caption, parse_mode="HTML", title=(title or query)[:60], performer=(performer or None), reply_markup=markup, **qp(reply_to_msg))
            return True
        except Exception:
            cache_del(ckey)
    try:
        await context.bot.send_chat_action(chat_id, "upload_document")
    except Exception:
        pass
    base = f"s_{new_token()}_{int(time.time()*1000)}"
    thumb_path = None
    try:
        if cover_url:
            try:
                thumb_path = await asyncio.to_thread(make_audio_thumb, cover_url, f"{base}c")
            except Exception:
                thumb_path = None
        path = await asyncio.to_thread(download_song_file, query, base)
        if not path or not os.path.exists(path):
            return False
        if os.path.getsize(path) > MAX_BYTES:
            return False
        thumb_file = None
        try:
            if thumb_path and os.path.exists(thumb_path):
                thumb_file = open(thumb_path, "rb")
            with open(path, "rb") as f:
                sent = await context.bot.send_audio(chat_id, audio=f, title=(title or query)[:60], performer=(performer or None), thumbnail=thumb_file, caption=caption, parse_mode="HTML", reply_markup=markup, **qp(reply_to_msg))
            if sent and sent.audio:
                cache_set(ckey, sent.audio.file_id)
            return True
        finally:
            try:
                if thumb_file:
                    thumb_file.close()
            except Exception:
                pass
    except Exception as e:
        logger.exception(e)
        return False
    finally:
        if thumb_path:
            rm(thumb_path)
        cleanup_base(base)

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    if not u:
        return
    msg = update.effective_message
    add_user(u, inc_start=True)
    if is_banned(u.id):
        return
    if not await check_join(update, context):
        return
    lang = get_lang(u.id)
    inner = T[lang]["welcome"].format(name=html.escape(u.first_name or ""), bot=html.escape(BOT_NAME))
    txt = box("🔵 " + html.escape(BOT_NAME), inner)
    try:
        await msg.reply_text(txt, parse_mode="HTML", reply_markup=get_main_menu(lang), **qp(msg))
    except Exception:
        await msg.reply_text(txt, parse_mode="HTML", reply_markup=get_main_menu(lang))

async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    if not u:
        return
    lang = get_lang(u.id)
    await update.effective_message.reply_text(box("📖", T[lang]["help"]), parse_mode="HTML", reply_markup=get_main_menu(lang), **qp(update.effective_message))

async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    if not u or u.id not in ADMIN_IDS:
        return
    await update.effective_message.reply_text(box("🔵 Admin", "پنل ادمین 👇\nUsers / Broadcast / Stats"), parse_mode="HTML", reply_markup=get_admin_panel())

def is_group_chat(update: Update):
    try:
        t = update.effective_chat.type
        return t in ("group", "supergroup")
    except Exception:
        return False

def should_respond_in_group(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_group_chat(update):
        return True
    msg = update.effective_message
    if not msg:
        return False
    if msg.voice or msg.audio or msg.video or msg.video_note:
        return True
    if msg.document and (msg.document.mime_type or "").startswith(("audio/", "video/")):
        return True
    text = (msg.text or msg.caption or "")
    if not text:
        return False
    try:
        me = context.bot.username
        if me and f"@{me}" in text:
            return True
        if msg.reply_to_message and msg.reply_to_message.from_user and msg.reply_to_message.from_user.is_bot:
            return True
        if text.strip().startswith("/"):
            return True
    except Exception:
        pass
    return False

async def do_recognize_flow(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if not msg:
        return
    u = update.effective_user
    if not u:
        return
    uid = u.id
    cid = update.effective_chat.id
    if is_banned(uid):
        return
    if not await check_join(update, context):
        return
    if is_group_chat(update) and not should_respond_in_group(update, context):
        return
    fobj = msg.voice or msg.audio or msg.video or msg.video_note or msg.document
    if not fobj:
        return
    if msg.document and not (msg.document.mime_type or "").startswith(("audio/", "video/")):
        return
    lang = get_lang(uid)
    status = await msg.reply_text(box("🔵", html.escape(T[lang]["listening"])), parse_mode="HTML", **qp(msg))
    base = f"r_{new_token()}_{int(time.time()*1000)}"
    os.makedirs("temp", exist_ok=True)
    in_path = f"temp/{base}_in"
    wav_path = f"temp/{base}.wav"
    try:
        tgfile = await fobj.get_file()
        await tgfile.download_to_drive(in_path)
        await asyncio.to_thread(run_cmd, ["ffmpeg", "-y", "-i", in_path, "-t", "45", "-vn", "-ar", "44100", "-ac", "2", wav_path], 60)
        if not os.path.exists(wav_path):
            wav_path = in_path
        info = await recognize(wav_path)
        await safe_delete(status)
        if not info:
            await msg.reply_text(box("🔵", html.escape(T[lang]["notfound"])), parse_mode="HTML", **qp(msg))
            return
        log_history(uid, info["title"], info["artist"])
        key = new_token()
        register(key, {"title": info["title"], "artist": info["artist"], "cover": info.get("cover", ""), "url": info.get("url", "")})
        cap = build_caption(info, info.get("url", ""), context.bot.username)
        if info.get("cover"):
            try:
                await msg.reply_photo(photo=info["cover"], caption=cap, parse_mode="HTML", reply_markup=song_markup(key, info), has_spoiler=True, **qp(msg))
            except Exception:
                await msg.reply_text(cap, parse_mode="HTML", reply_markup=song_markup(key, info), link_preview_options=NO_PREVIEW, **qp(msg))
        else:
            await msg.reply_text(cap, parse_mode="HTML", reply_markup=song_markup(key, info), link_preview_options=NO_PREVIEW, **qp(msg))
        await send_mp3_auto(cid, f"{info['title']} {info['artist']}", context, msg, title=info["title"], performer=info["artist"], markup=audio_markup(key), cover_url=info.get("cover", ""))
    except Exception as e:
        logger.exception(e)
        try:
            await safe_delete(status)
        except Exception:
            pass
    finally:
        rm(in_path)
        rm(wav_path)
        cleanup_base(base)

async def do_search_and_send(update: Update, context: ContextTypes.DEFAULT_TYPE, query: str):
    msg = update.effective_message
    u = update.effective_user
    if not u or not msg:
        return
    uid = u.id
    cid = update.effective_chat.id
    lang = get_lang(uid)
    query = (query or "").strip()
    if not query:
        return
    url = find_url(query)
    if url and "spotify.com" in url.lower():
        sq = await asyncio.to_thread(spotify_to_query, url)
        if sq:
            query = sq
        url = None
    if url and ("youtube.com" in url or "youtu.be" in url or "instagram.com" in url or "tiktok.com" in url or "soundcloud.com" in url or "music.apple.com" in url):
        base = f"lk_{uid}_{msg.message_id}_{int(time.time())}"
        processing = await msg.reply_text(box("🔗", "⏳ در حال دانلود آهنگ کامل..."), parse_mode="HTML", **qp(msg))
        try:
            apath = await asyncio.to_thread(download_audio_link, url, base)
            await safe_delete(processing)
            if apath and os.path.exists(apath) and os.path.getsize(apath) > 0 and os.path.getsize(apath) <= MAX_BYTES:
                with open(apath, "rb") as f:
                    await context.bot.send_audio(cid, audio=f, title=query[:60], caption=f"🎧 <b>{html.escape(query[:100])}</b>\n{DIV}\n🔵 @{context.bot.username}", parse_mode="HTML", **qp(msg))
                log_history(uid, query[:60], "")
            else:
                await msg.reply_text(box("🔵", html.escape(T[lang]["dl_fail"])), parse_mode="HTML", **qp(msg))
        except Exception as e:
            logger.exception(e)
            try:
                await safe_delete(processing)
            except Exception:
                pass
        finally:
            cleanup_base(base)
        return
    if url:
        base = f"du_{new_token()}_{int(time.time())}"
        pm = await msg.reply_text(box("🔵", html.escape(T[lang]["searching"])), parse_mode="HTML", **qp(msg))
        try:
            apath = await asyncio.to_thread(download_audio_link, url, base)
            await safe_delete(pm)
            if apath and os.path.exists(apath) and os.path.getsize(apath) > 0 and os.path.getsize(apath) <= MAX_BYTES:
                with open(apath, "rb") as f:
                    await context.bot.send_audio(cid, audio=f, title=query[:60], caption=f"🎧 <b>{html.escape(query[:100])}</b>\n{DIV}\n🔵 @{context.bot.username}", parse_mode="HTML", **qp(msg))
                log_history(uid, query[:60], "")
            else:
                await msg.reply_text(box("🔵", html.escape(T[lang]["dl_fail"])), parse_mode="HTML", **qp(msg))
        except Exception as e:
            logger.exception(e)
            try:
                await safe_delete(pm)
            except Exception:
                pass
        finally:
            cleanup_base(base)
        return
    processing = await msg.reply_text(box("🔵", html.escape(T[lang]["searching"] + f"\n{query[:60]}")), parse_mode="HTML", **qp(msg))
    try:
        tracks = await search_tracks(query, limit=6)
        if tracks:
            title, artist = tracks[0]
        else:
            title, artist = query, ""
        log_history(uid, title, artist)
        key = new_token()
        register(key, {"title": title, "artist": artist, "cover": "", "url": ""})
        await safe_delete(processing)
        ok = await send_mp3_auto(cid, f"{title} {artist}".strip(), context, msg, title=title, performer=artist or None, markup=song_markup(key, {"title": title, "artist": artist or "—"}), cover_url="")
        if not ok:
            await msg.reply_text(box("🔵", html.escape(T[lang]["dl_fail"])), parse_mode="HTML", **qp(msg))
    except Exception as e:
        logger.exception(e)
        try:
            await safe_delete(processing)
        except Exception:
            pass

async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    u = update.effective_user
    if not msg or not u:
        return
    txt_raw = ((msg.text or "") or (msg.caption or "")).strip()
    if not txt_raw:
        return
    uid = u.id
    add_user(u, inc_start=False)
    if is_banned(uid):
        return
    if is_group_chat(update) and not should_respond_in_group(update, context):
        return
    txt = txt_raw
    try:
        if context.bot.username and f"@{context.bot.username}" in txt:
            txt = txt.replace(f"@{context.bot.username}", "").strip()
    except Exception:
        pass
    if uid in broadcast_wait and uid in ADMIN_IDS:
        broadcast_wait.discard(uid)
        users = get_all_users()
        await msg.reply_text(f"📣 Sending to {len(users)}...")
        s = 0
        for t in users:
            try:
                await context.bot.send_message(t, txt_raw)
                s += 1
                await asyncio.sleep(0.05)
            except Exception:
                continue
        await msg.reply_text(f"✅ Sent: {s}")
        return
    if uid in support_wait:
        support_wait.discard(uid)
        lang = get_lang(uid)
        await msg.reply_text(box("💬", html.escape(T[lang]["support_ok"])), parse_mode="HTML", reply_markup=get_main_menu(lang))
        for adm in ADMIN_IDS:
            try:
                await context.bot.send_message(adm, f"📩 Support from <code>{uid}</code>:\n{html.escape(txt_raw[:1000])}", parse_mode="HTML")
            except Exception:
                pass
        return
    if uid in feedback_wait:
        ftype = feedback_wait.pop(uid, "idea")
        rate = 0
        if ftype == "rate":
            try:
                ch = txt_raw.strip()[0]
                if ch.isdigit():
                    rate = max(1, min(5, int(ch)))
            except Exception:
                rate = 0
        add_feedback(uid, ftype, txt_raw[:1000], rate)
        lang = get_lang(uid)
        await msg.reply_text(box("💡", html.escape(T[lang]["feedback_ok"])), parse_mode="HTML", reply_markup=get_main_menu(lang))
        for adm in ADMIN_IDS:
            try:
                await context.bot.send_message(adm, f"💡 Feedback [{html.escape(ftype)}] from <code>{uid}</code> rate={rate}:\n{html.escape(txt_raw[:1000])}", parse_mode="HTML")
            except Exception:
                pass
        return
    if not await check_join(update, context):
        return
    lang = get_lang(uid)
    if txt.startswith("/start"):
        await cmd_start(update, context)
        return
    if txt.startswith("/admin"):
        await cmd_admin(update, context)
        return
    if txt.startswith("/help") or txt in ["📖 راهنما", "📖 Help"]:
        await cmd_help(update, context)
        return
    if txt in ["🎧 تشخیص آهنگ", "🎧 Detect"]:
        await msg.reply_text(box("🎧", html.escape(T[lang]["detect_hint"])), parse_mode="HTML", **qp(msg))
        return
    if txt in ["🔎 جست‌وجوی آهنگ", "🔎 Search"]:
        await msg.reply_text(box("🔎", T[lang]["search_hint"]), parse_mode="HTML", **qp(msg))
        return
    if txt in ["📜 تاریخچه", "📜 History"]:
        rows = get_history(uid)
        if not rows:
            await msg.reply_text(box("📜", html.escape(T[lang]["no_history"])), parse_mode="HTML", **qp(msg))
            return
        lines = []
        for i, (hid, t, a) in enumerate(rows, 1):
            lines.append(f"{i}. 🎵 <b>{html.escape(str(t))}</b>\n👤 {html.escape(str(a) or '—')}")
        kb = []
        for hid, t, a in rows:
            kb.append([InlineKeyboardButton(f"🎵 {str(t)[:24]}", callback_data=f"hist_{hid}")])
        kb.append([InlineKeyboardButton("◀️ Close", callback_data="cancel")])
        await msg.reply_text(box("📜 " + T[lang]["history_title"], html.escape(T[lang]["history_hint"]) + "\n\n" + "\n\n".join(lines)), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb), **qp(msg))
        return
    if txt in ["🌐 زبان / Language", "🌐 Language"]:
        await msg.reply_text(box("🌐", "Language / زبان 👇"), parse_mode="HTML", reply_markup=get_lang_keyboard(), **qp(msg))
        return
    if txt in ["💬 پشتیبانی", "💬 Support"]:
        support_wait.add(uid)
        await msg.reply_text(box("💬", html.escape(T[lang]["support_ask"])), parse_mode="HTML", **qp(msg))
        return
    if txt in ["💡 نظر / پیشنهاد", "💡 Feedback"]:
        await msg.reply_text(box("💡", html.escape(T[lang]["feedback_ask"])), parse_mode="HTML", reply_markup=get_feedback_keyboard(), **qp(msg))
        return
    await do_search_and_send(update, context, txt)

async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not q:
        return
    try:
        await q.answer()
    except Exception:
        pass
    u = q.from_user
    if not u:
        return
    uid = u.id
    cid = q.message.chat_id if q.message else uid
    data = q.data or ""
    if is_banned(uid):
        return
    try:
        if data == "cancel":
            support_wait.discard(uid)
            feedback_wait.pop(uid, None)
            broadcast_wait.discard(uid)
            try:
                await q.message.delete()
            except Exception:
                pass
            return
        if data == "check_join":
            try:
                await q.message.delete()
            except Exception:
                pass
            if await check_join(update, context):
                await cmd_start(update, context)
            return
        if data in ("lang_fa", "lang_en"):
            nl = "fa" if data == "lang_fa" else "en"
            set_lang(uid, nl)
            await q.message.edit_text(box("🌐", html.escape(T[nl]["lang_ok"])), parse_mode="HTML")
            await context.bot.send_message(cid, "👇", reply_markup=get_main_menu(nl))
            return
        if data in ("fb_suggest", "fb_critic", "fb_rate"):
            ftype = {"fb_suggest": "suggest", "fb_critic": "critic", "fb_rate": "rate"}[data]
            feedback_wait[uid] = ftype
            lang = get_lang(uid)
            await context.bot.send_message(cid, box("💡", html.escape(T[lang]["feedback_ask"])), parse_mode="HTML")
            return
        if data == "admin_stats":
            if uid not in ADMIN_IDS:
                return
            total = count_users()
            await q.message.edit_text(box("📊 Admin", f"👥 Users: {total}"), parse_mode="HTML", reply_markup=get_admin_panel())
            return
        if data.startswith("admin_users:"):
            if uid not in ADMIN_IDS:
                return
            try:
                page = int(data.split(":")[1])
            except Exception:
                page = 0
            total = count_users()
            rows = get_users_page(page)
            per = 10
            maxp = (total-1)//per if total else 0
            if not rows:
                body = "No users yet."
            else:
                lines = []
                for u2, un, nm, lg, jt in rows:
                    try:
                        j = datetime.fromtimestamp(jt).strftime("%Y/%m/%d") if jt else "—"
                    except Exception:
                        j = "—"
                    lines.append(f"• <code>{u2}</code> | {html.escape(str(nm or '—'))} | @{html.escape(str(un or '—'))} | {lg} | {j}")
                body = "\n".join(lines) + f"\n\n📄 Page {page+1}/{maxp+1} | Total {total}"
            kb = []
            r = []
            if page > 0:
                r.append(InlineKeyboardButton("◀️ Prev", callback_data=f"admin_users:{page-1}"))
            if page < maxp:
                r.append(InlineKeyboardButton("Next ▶️", callback_data=f"admin_users:{page+1}"))
            if r:
                kb.append(r)
            kb.append([InlineKeyboardButton("◀️ Back", callback_data="admin_back")])
            await q.message.edit_text(box("👥 Users", body), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))
            return
        if data == "admin_back":
            if uid not in ADMIN_IDS:
                return
            await q.message.edit_text(box("🔵 Admin", "پنل ادمین 👇"), parse_mode="HTML", reply_markup=get_admin_panel())
            return
        if data == "admin_broadcast":
            if uid not in ADMIN_IDS:
                return
            broadcast_wait.add(uid)
            await q.message.edit_text(box("📣", "متن بعدی به همه ارسال می‌شود 👇"), parse_mode="HTML", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Cancel", callback_data="admin_back")]]))
            return
        if data.startswith("hist_"):
            try:
                hid = int(data.split("_")[1])
            except Exception:
                return
            with db_lock:
                row = con.execute("SELECT title, artist FROM history WHERE id=? AND user_id=?", (hid, uid)).fetchone()
            if not row:
                await q.answer("Not found", show_alert=True)
                return
            title, artist = row
            await context.bot.send_chat_action(cid, "upload_document")
            await send_mp3_auto(cid, f"{title} {artist}".strip(), context, q.message, title=title, performer=artist or None)
            return
        if data.startswith("ly:"):
            key = data.split(":", 1)[1]
            info = pending.get(key)
            if not info:
                await q.answer("Expired", show_alert=True)
                return
            lyr = await asyncio.to_thread(fetch_lyrics, info["title"], info["artist"])
            if not lyr:
                await q.answer("No lyrics", show_alert=True)
                return
            chunks = [lyr[i:i+3500] for i in range(0, min(len(lyr), 10500), 3500)]
            for i, ch in enumerate(chunks):
                head = f"{info['title']} — {info['artist']}\n\n" if i == 0 else ""
                await context.bot.send_message(cid, box("🔤 Lyrics", html.escape(head + ch)), parse_mode="HTML", **qp(q.message))
            return
        if data.startswith("ar:"):
            key = data.split(":", 1)[1]
            info = pending.get(key)
            if not info:
                await q.answer("Expired", show_alert=True)
                return
            tracks = await search_tracks(info["artist"], limit=6)
            if not tracks:
                await q.answer("Not found", show_alert=True)
                return
            lines = [f"{i}. 🎵 <b>{html.escape(t)}</b>\n👤 {html.escape(a)}" for i, (t, a) in enumerate(tracks, 1)]
            await context.bot.send_message(cid, box("🎤 Artist", "\n\n".join(lines)), parse_mode="HTML", **qp(q.message))
            return
        if data.startswith("wr:"):
            await q.answer("Send another part 🎧", show_alert=True)
            return
    except Exception as e:
        logger.exception(f"callback {data}: {e}")

async def on_admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    if not u or u.id not in ADMIN_IDS:
        return
    txt = (update.effective_message.text or "").strip()
    parts = txt.split()
    if txt.startswith("/ban") and len(parts) >= 2 and parts[1].isdigit():
        with db_lock:
            con.execute("INSERT OR REPLACE INTO bans (user_id, reason) VALUES (?,?)", (int(parts[1]), " ".join(parts[2:])))
            con.commit()
        await update.effective_message.reply_text(f"✅ {parts[1]} banned.")
    elif txt.startswith("/unban") and len(parts) >= 2 and parts[1].isdigit():
        with db_lock:
            con.execute("DELETE FROM bans WHERE user_id=?", (int(parts[1]),))
            con.commit()
        await update.effective_message.reply_text(f"✅ {parts[1]} unbanned.")

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")
    def log_message(self, *a):
        pass

def run_health():
    try:
        port = int(os.getenv("PORT", "8000"))
        HTTPServer(("0.0.0.0", port), H).serve_forever()
    except Exception as e:
        logger.error(e)

def main():
    Thread(target=run_health, daemon=True).start()
    async def post_init(a):
        try:
            from telegram import BotCommand
            await a.bot.set_my_commands([BotCommand("start", "Start"), BotCommand("help", "Help"), BotCommand("admin", "Admin")])
        except Exception:
            pass
    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("admin", cmd_admin))
    app.add_handler(CommandHandler(["ban", "unban"], on_admin_cmd))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO | filters.VIDEO | filters.VIDEO_NOTE | filters.Document.AUDIO | filters.Document.VIDEO, do_recognize_flow))
    app.add_handler(MessageHandler((filters.TEXT | filters.CAPTION) & ~filters.COMMAND, on_text))
    print("Bot started...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
