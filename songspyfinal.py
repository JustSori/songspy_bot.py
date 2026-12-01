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
    ReplyParameters, LinkPreviewOptions, BotCommand,
    ReplyKeyboardMarkup, KeyboardButton
)
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    CallbackQueryHandler, ContextTypes, filters,
)
from shazamio import Shazam

# ───────────────────────── تنظیمات ─────────────────────────
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_IDS = [int(x) for x in os.getenv("ADMIN_ID", "0").split(",") if x.strip().isdigit()]
FORCE_CHANNEL = os.getenv("FORCE_CHANNEL", "").strip()
BOT_NAME = os.getenv("BOT_NAME", "MusicYab")

MAX_BYTES = 49 * 1024 * 1024
PENDING_TTL = 1800
JUNK_EXT = (".part", ".json", ".ytdl", ".tmp")
DIV = "━━━━━━━━━━━━━━━"

if not BOT_TOKEN or len(BOT_TOKEN) < 20:
    raise ValueError("BOT_TOKEN را در Environment ست کن")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ───────────────────────── دیتابیس ─────────────────────────
con = sqlite3.connect("users.db", check_same_thread=False)
db_lock = Lock()
with db_lock:
    con.execute("CREATE TABLE IF NOT EXISTS users (user_id INTEGER PRIMARY KEY, username TEXT DEFAULT '', name TEXT DEFAULT '', start_count INTEGER DEFAULT 0, joined_at INTEGER DEFAULT 0)")
    con.execute("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, file_id TEXT, ftype TEXT)")
    con.execute("CREATE TABLE IF NOT EXISTS history (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, title TEXT, artist TEXT, cover TEXT DEFAULT '', created INTEGER DEFAULT 0)")
    con.execute("CREATE TABLE IF NOT EXISTS favorites (user_id INTEGER, hist_id INTEGER, created INTEGER, PRIMARY KEY (user_id, hist_id))")
    con.execute("CREATE TABLE IF NOT EXISTS bans (user_id INTEGER PRIMARY KEY, reason TEXT, created INTEGER)")
    con.execute("CREATE TABLE IF NOT EXISTS stats (key TEXT PRIMARY KEY, value INTEGER DEFAULT 0)")
    con.execute("INSERT OR IGNORE INTO stats VALUES ('processed', 0)")
    con.commit()

pending = {}
timers = {}
user_nav = {}
broadcast_wait = set()
URL_RE = re.compile(r'https?://[^\s]+')

def qp(msg):
    try:
        return {"reply_parameters": ReplyParameters(message_id=msg.message_id, allow_sending_without_reply=True)}
    except Exception:
        return {}

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)

def new_token():
    return secrets.token_hex(4)

def box(stage, body, footer=""):
    t = f"{stage}\n{DIV}\n<blockquote>{body}</blockquote>"
    if footer:
        t += f"\n{DIV}\n{footer}"
    return t

def day_start_ts():
    d = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    return int(d.timestamp())

def add_user(u):
    now = int(time.time())
    try:
        with db_lock:
            con.execute("INSERT OR IGNORE INTO users (user_id, username, name, start_count, joined_at) VALUES (?,?,?,?,?)", (u.id, u.username or "", u.first_name or "", 0, now))
            con.execute("UPDATE users SET username=?, name=?, start_count=start_count+1 WHERE user_id=?", (u.username or "", u.first_name or "", u.id))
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

def ban_user(uid, reason=""):
    with db_lock:
        con.execute("INSERT OR REPLACE INTO bans (user_id, reason, created) VALUES (?,?,?)", (uid, reason, int(time.time())))
        con.commit()

def unban_user(uid):
    with db_lock:
        con.execute("DELETE FROM bans WHERE user_id=?", (uid,))
        con.commit()

def get_bans():
    with db_lock:
        return con.execute("SELECT user_id, reason FROM bans ORDER BY created DESC").fetchall()

def count_users():
    with db_lock:
        return con.execute("SELECT COUNT(*) FROM users").fetchone()[0]

def get_all_users():
    with db_lock:
        return [r[0] for r in con.execute("SELECT user_id FROM users").fetchall()]

def get_users_page(page=0, per_page=15):
    with db_lock:
        return con.execute("SELECT user_id, username, name, joined_at FROM users ORDER BY joined_at DESC LIMIT ? OFFSET ?", (per_page, page*per_page)).fetchall()

def get_stats():
    with db_lock:
        total = con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        starts = con.execute("SELECT SUM(start_count) FROM users").fetchone()[0] or 0
        proc = con.execute("SELECT value FROM stats WHERE key='processed'").fetchone()[0]
    return total, starts, proc

def get_daily_stats():
    ds = day_start_ts()
    with db_lock:
        new_users = con.execute("SELECT COUNT(*) FROM users WHERE joined_at>=?", (ds,)).fetchone()[0] or 0
        songs_today = con.execute("SELECT COUNT(*) FROM history WHERE created>=?", (ds,)).fetchone()[0] or 0
        active = con.execute("SELECT COUNT(DISTINCT user_id) FROM history WHERE created>=?", (ds,)).fetchone()[0] or 0
        top = con.execute("SELECT artist, COUNT(*) c FROM history WHERE created>=? AND artist!='' GROUP BY artist ORDER BY c DESC LIMIT 3", (ds,)).fetchall()
    return new_users, songs_today, active, top

def inc_usage():
    try:
        with db_lock:
            con.execute("UPDATE stats SET value=value+1 WHERE key='processed'")
            con.commit()
    except Exception:
        pass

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
    except Exception as e:
        logger.error(e)

def cache_del(key):
    try:
        with db_lock:
            con.execute("DELETE FROM cache WHERE key=?", (key,))
            con.commit()
    except Exception:
        pass

def log_history(user_id, title, artist, cover=""):
    try:
        with db_lock:
            con.execute("INSERT INTO history (user_id, title, artist, cover, created) VALUES (?,?,?,?,?)", (user_id, title or "", artist or "", cover or "", int(time.time())))
            con.execute("DELETE FROM history WHERE user_id=? AND id NOT IN (SELECT id FROM history WHERE user_id=? ORDER BY id DESC LIMIT 10)", (user_id, user_id))
            con.commit()
    except Exception as e:
        logger.error(e)

def get_history(user_id, limit=10):
    try:
        with db_lock:
            return con.execute("SELECT id, title, artist, COALESCE(cover,'') FROM history WHERE user_id=? ORDER BY id DESC LIMIT ?", (user_id, limit)).fetchall()
    except Exception:
        return []

def clear_history(user_id):
    try:
        with db_lock:
            con.execute("DELETE FROM history WHERE user_id=?", (user_id,))
            con.commit()
    except Exception:
        pass

def is_fav(uid, hid):
    with db_lock:
        return con.execute("SELECT 1 FROM favorites WHERE user_id=? AND hist_id=?", (uid, hid)).fetchone() is not None

def toggle_fav(uid, hid):
    with db_lock:
        if con.execute("SELECT 1 FROM favorites WHERE user_id=? AND hist_id=?", (uid, hid)).fetchone():
            con.execute("DELETE FROM favorites WHERE user_id=? AND hist_id=?", (uid, hid))
            con.commit()
            return False
        con.execute("INSERT OR IGNORE INTO favorites (user_id, hist_id, created) VALUES (?,?,?)", (uid, hid, int(time.time())))
        con.commit()
        return True

def get_favs(uid):
    with db_lock:
        return con.execute("SELECT h.id, h.title, h.artist, COALESCE(h.cover,'') FROM favorites f JOIN history h ON h.id=f.hist_id WHERE f.user_id=? ORDER BY f.created DESC", (uid,)).fetchall()

def get_user_profile(user_id):
    with db_lock:
        row = con.execute("SELECT username, name, start_count, joined_at FROM users WHERE user_id=?", (user_id,)).fetchone()
        if not row:
            return None
        username, name, starts, joined = row
        songs = con.execute("SELECT COUNT(*) FROM history WHERE user_id=?", (user_id,)).fetchone()[0] or 0
        favc = con.execute("SELECT COUNT(*) FROM favorites WHERE user_id=?", (user_id,)).fetchone()[0] or 0
    try:
        jdate = datetime.fromtimestamp(joined).strftime("%Y/%m/%d") if joined else "نامشخص"
    except Exception:
        jdate = "نامشخص"
    return {"username": username or "", "name": name or "", "starts": starts or 0, "joined": jdate, "songs": songs, "favc": favc}

def build_profile_text(p, user_id):
    if not p:
        return box("🔵 پروفایل من", "هنوز پروفایلی ثبت نشده. /start رو بزن. 👇")
    uname = f"@{p['username']}" if p["username"] else "—"
    body = f"👤 نام: <b>{html.escape(p['name'])}</b>\n🆔 آیدی: <code>{user_id}</code>\n🔗 یوزرنیم: {uname}\n📅 عضویت: {p['joined']}\n🎶 تشخیص‌ها: {p['songs']}\n❤️ علاقه‌مندی‌ها: {p['favc']}"
    return box("🔵 پروفایل من", body, "👇 از منوی زیر استفاده کن:")

def find_url(text):
    m = URL_RE.search(text or "")
    return m.group(0).strip().rstrip(').,]}"\'') if m else None

async def safe_delete(msg):
    try:
        await msg.delete()
    except Exception:
        pass

async def try_delete(context, chat_id, msg_id):
    try:
        await context.bot.delete_message(chat_id, msg_id)
    except Exception:
        pass

async def clear_nav(context, user_id, chat_id, keep_id=None):
    lst = user_nav.get(user_id, [])
    for mid in lst:
        if keep_id and mid == keep_id:
            continue
        try:
            await context.bot.delete_message(chat_id, mid)
        except Exception:
            pass
    user_nav[user_id] = [keep_id] if keep_id else []

async def nav_push(user_id, msg_id):
    lst = user_nav.get(user_id, [])
    lst.append(msg_id)
    user_nav[user_id] = lst[-5:]

def rm(path):
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except Exception:
        pass

def cleanup_base(base):
    for x in glob.glob(f"temp/{base}.*"):
        rm(x)

def good_files(base):
    return [c for c in glob.glob(f"temp/{base}.*") if not c.endswith(JUNK_EXT)]

def expire(key):
    timers.pop(key, None)
    p = pending.pop(key, None)
    if p:
        rm(p.get("audio"))

def register(key, data):
    old = pending.get(key)
    if old and old.get("audio") and old.get("audio") != data.get("audio"):
        rm(old["audio"])
    pending[key] = data
    t = timers.pop(key, None)
    if t:
        t.cancel()
    try:
        timers[key] = asyncio.get_running_loop().call_later(PENDING_TTL, expire, key)
    except Exception:
        pass

def run_cmd(cmd, timeout):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0:
            logger.error("CMD failed (%s): %s", " ".join(cmd[:2]), (r.stderr or "")[-800:])
            return False
        return True
    except Exception as e:
        logger.error("CMD error (%s): %s", " ".join(cmd[:2]), e)
        return False

def yt_base():
    cmd = ["yt-dlp", "--socket-timeout", "20", "--retries", "3", "--concurrent-fragments", "4"]
    if os.path.exists("cookies.txt"):
        cmd += ["--cookies", "cookies.txt"]
    return cmd

def extract_audio(inp, out, start=0, dur=60):
    cmd = ["ffmpeg", "-y"]
    if start:
        cmd += ["-ss", str(start)]
    cmd += ["-i", inp, "-t", str(dur), "-vn", "-ar", "44100", "-ac", "2", "-b:a", "128k", out]
    run_cmd(cmd, 120)

def pick_audio(base):
    cands = good_files(base)
    for f in cands:
        if f.endswith(".mp3"):
            return f
    return cands[0] if cands else ""

def download_song_file(query, base):
    os.makedirs("temp", exist_ok=True)
    tmpl = f"temp/{base}.%(ext)s"
    for src in ("ytsearch1", "scsearch1"):
        cmd = yt_base() + ["-x", "--audio-format", "mp3", "--no-playlist", "--quiet", "--no-warnings", "--max-filesize", "48M", "-o", tmpl, f"{src}:{query}"]
        run_cmd(cmd, 120)
        f = pick_audio(base)
        if f and os.path.exists(f) and os.path.getsize(f) > 0:
            return f
        cleanup_base(base)
    return ""

def download_video_file(url, base):
    os.makedirs("temp", exist_ok=True)
    tmpl = f"temp/{base}.%(ext)s"
    cmd = yt_base() + ["-f", "best[height<=720][filesize<48M]/best[filesize<48M]/best", "--no-playlist", "--quiet", "--no-warnings", "--max-filesize", "48M", "-o", tmpl, url]
    run_cmd(cmd, 180)
    cands = good_files(base)
    for ext in (".mp4", ".mkv", ".webm", ".mov"):
        for f in cands:
            if f.endswith(ext):
                return f
    return cands[0] if cands else ""

def download_audio_link(url, base):
    os.makedirs("temp", exist_ok=True)
    tmpl = f"temp/{base}.%(ext)s"
    cmd = yt_base() + ["-x", "--audio-format", "mp3", "--no-playlist", "--quiet", "--no-warnings", "--max-filesize", "48M", "-o", tmpl, url]
    run_cmd(cmd, 180)
    return pick_audio(base)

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
        if run_cmd(cmd, 20) and os.path.exists(fixed) and 0 < os.path.getsize(fixed) < 200*1024:
            rm(raw)
            return fixed
        if os.path.exists(raw) and 0 < os.path.getsize(raw) < 200*1024:
            rm(fixed)
            return raw
        rm(raw); rm(fixed)
        return None
    except Exception:
        return None

async def recognize(path):
    try:
        sh = Shazam()
        fn = getattr(sh, "recognize", None) or sh.recognize_song
        res = await fn(path)
        if res and res.get("track"):
            t = res["track"]
            return {"title": t.get("title", "نامشخص"), "artist": t.get("subtitle", "نامشخص"), "cover": (t.get("images") or {}).get("coverart", ""), "url": t.get("url", "")}
    except Exception as e:
        logger.error(e)
    return None

async def search_tracks(text, limit=6):
    out = []
    try:
        res = await Shazam().search_track(text, limit=limit)
        hits = (res or {}).get("tracks", {}).get("hits", [])
        for h in hits:
            d = h.get("heading", {}) or {}
            if d.get("title"):
                out.append((d.get("title", ""), d.get("subtitle", "")))
    except Exception as e:
        logger.error(e)
    return out

# ───────────────────────── ظاهر بلو‌سیمی ─────────────────────────
def build_caption(info, src_url, bot_username):
    t = html.escape(f"{info['title']} — {info['artist']}")
    name = html.escape(BOT_NAME)
    cap = f"<blockquote><code>{t}</code></blockquote>\n{DIV}\n🔵 <a href=\"https://t.me/{bot_username}\">{name}</a> | تشخیص آهنگ 🧑‍🎤"
    if src_url:
        cap += f" | <a href=\"{html.escape(src_url, quote=True)}\">source</a>"
    return cap

def song_markup(key, info):
    qenc = quote_plus(f"{info['title']} {info['artist']}")
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔹 Google", url=f"https://www.google.com/search?q={qenc}"),
         InlineKeyboardButton("🔹 YouTube Music", url=f"https://music.youtube.com/search?q={qenc}"),
         InlineKeyboardButton("🔹 Spotify", url=f"https://open.spotify.com/search/{qenc}")],
        [InlineKeyboardButton("🔍 جست‌وجو بر اساس هنرمند", callback_data=f"ar:{key}")],
        [InlineKeyboardButton("❌ آهنگ اشتباهه؟", callback_data=f"wr:{key}")],
    ])

def audio_markup(key):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("🔤 متن ترانه", callback_data=f"ly:{key}"),
        InlineKeyboardButton("🔍 هنرمند", callback_data=f"ar:{key}"),
    ]])

# منو اصلی دقیقاً مثل اسکرین بلو‌سیم: ۱ کامل، ۲تایی، ۱ کامل، ۱ کامل، ۲تایی، ۲تایی، ۱ کامل
def get_main_reply():
    return ReplyKeyboardMarkup([
        [KeyboardButton("🎧 تشخیص آهنگ")],
        [KeyboardButton("📅 تاریخچه"), KeyboardButton("📁 علاقه‌مندی‌ها")],
        [KeyboardButton("🔃 جست‌وجوی آهنگ")],
        [KeyboardButton("📖 راهنما")],
        [KeyboardButton("🗑 پاک کردن تاریخچه"), KeyboardButton("👤 پروفایل من")],
        [KeyboardButton("💬 پشتیبانی"), KeyboardButton("🧾 آهنگ‌های من")],
        [KeyboardButton("🌐 Language / زبان")],
    ], resize_keyboard=True, is_persistent=True)

def get_profile_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔹 آهنگ‌های من", callback_data="show_history")],
        [InlineKeyboardButton("🔹 علاقه‌مندی‌ها", callback_data="show_favs")],
        [InlineKeyboardButton("◀️ بستن", callback_data="cancel_action")],
    ])

def get_admin_panel():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔹 آمار کلی", callback_data="admin_stats")],
        [InlineKeyboardButton("🔹 آمار امروز", callback_data="admin_daily")],
        [InlineKeyboardButton("🔹 لیست کاربران", callback_data="admin_users:0")],
        [InlineKeyboardButton("🔹 لیست بن", callback_data="admin_bans")],
        [InlineKeyboardButton("🔹 ارسال همگانی", callback_data="admin_broadcast")]
    ])

def get_cancel_keyboard():
    return InlineKeyboardMarkup([[InlineKeyboardButton("◀️ انصراف", callback_data="cancel_broadcast")]])

def build_history_keyboard(rows, uid):
    kb = []
    for r in rows:
        hid, track = r[0], r[1]
        heart = "❤️" if is_fav(uid, hid) else "🤍"
        kb.append([InlineKeyboardButton(f"🎵 {str(track)[:22]}", callback_data=f"hist_{hid}"), InlineKeyboardButton(heart, callback_data=f"fav_{hid}")])
    kb.append([InlineKeyboardButton("◀️ بستن", callback_data="cancel_action")])
    return InlineKeyboardMarkup(kb)

def format_history_text(rows):
    lines = []
    for i, r in enumerate(rows, 1):
        _, track, artist = r[0], r[1], (r[2] if len(r) > 2 else "")
        lines.append(f"{i}. 🎵 <b>{html.escape(str(track))}</b>\n👤 {html.escape(str(artist) or 'نامشخص')}")
    return box("🔵 آهنگ‌های من", "برای دانلود دوباره روی اسم بزن، برای علاقه‌مندی روی 🤍 بزن.\n\n" + "\n\n".join(lines))

def format_fav_text(rows):
    if not rows:
        return box("🔵 علاقه‌مندی‌ها", "هنوز چیزی اضافه نکردی. 🤍")
    lines = []
    for i, r in enumerate(rows, 1):
        _, track, artist = r[0], r[1], (r[2] if len(r) > 2 else "")
        lines.append(f"{i}. 🎵 <b>{html.escape(str(track))}</b>\n👤 {html.escape(str(artist) or 'نامشخص')}")
    return box("🔵 علاقه‌مندی‌ها", "\n\n".join(lines))

def format_daily_text():
    nu, songs, active, top = get_daily_stats()
    t = "\n".join([f"🎤 {html.escape(str(a))}: {c}" for a, c in top]) if top else "هنوز فعالیتی ثبت نشده."
    return box("🔵 آمار امروز", f"🆕 کاربران جدید: {nu}\n🎶 تشخیص امروز: {songs}\n🔥 کاربران فعال: {active}\n\n⭐ تاپ امروز:\n{t}")

def format_users_text(rows, page, total, per_page=15):
    if not rows:
        return box("🔵 لیست کاربران", "هنوز کاربری ثبت نشده. 👇")
    lines = []
    for uid, uname, name, joined in rows:
        try:
            j = datetime.fromtimestamp(joined).strftime("%Y/%m/%d") if joined else "—"
        except Exception:
            j = "—"
        un = f"@{uname}" if uname else "—"
        lines.append(f"• <code>{uid}</code> | {html.escape(str(name or '—'))} | {un} | {j}")
    max_page = (total-1)//per_page if total>0 else 0
    return box("🔵 لیست کاربران", "\n".join(lines), f"📄 صفحه {page+1} از {max_page+1} | 👥 کل: {total}")

def users_markup(page, total, per_page=15):
    max_page = (total-1)//per_page if total>0 else 0
    row = []
    if page > 0:
        row.append(InlineKeyboardButton("◀️ قبلی", callback_data=f"admin_users:{page-1}"))
    if page < max_page:
        row.append(InlineKeyboardButton("بعدی ▶️", callback_data=f"admin_users:{page+1}"))
    kb = [row] if row else []
    kb.append([InlineKeyboardButton("◀️ بازگشت به پنل", callback_data="admin_back")])
    return InlineKeyboardMarkup(kb)

async def check_join(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not FORCE_CHANNEL:
        return True
    try:
        m = await context.bot.get_chat_member(FORCE_CHANNEL, update.effective_user.id)
        if m.status in ("member", "administrator", "creator", "restricted"):
            return True
    except Exception as e:
        logger.error("check_join: %s", e)
        return True
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("🔔 عضویت در کانال", url=f"https://t.me/{FORCE_CHANNEL.replace('@','')}")]])
    if update.callback_query:
        await update.callback_query.answer("🔒 اول در کانال عضو شو", show_alert=True)
    elif update.message:
        await update.message.reply_text(box("🔵 عضویت لازم", "برای استفاده، اول در کانال عضو شو 👇"), reply_markup=kb, parse_mode="HTML", **qp(update.message))
    return False

async def send_mp3_auto(chat_id, query, context, reply_to_msg, title=None, performer=None, markup=None, cover_url=None):
    raw_title = (title or query)[:60]
    raw_perf = performer or ""
    show = f"{raw_title} — {raw_perf}" if raw_perf else raw_title
    caption = f"<blockquote>🎧 {html.escape(show)}</blockquote>\n{DIV}\n🔵 @{context.bot.username}"
    ckey = f"mp3:{query.lower().strip()}"
    fid = cache_get(ckey)
    if fid:
        try:
            await context.bot.send_audio(chat_id, audio=fid, caption=caption, parse_mode="HTML", title=(title or query)[:60], performer=(performer or None), reply_markup=markup, **qp(reply_to_msg))
            return True
        except Exception as e:
            logger.warning("cached: %s", e)
            cache_del(ckey)
    try:
        await context.bot.send_chat_action(chat_id, "upload_document")
    except Exception:
        pass
    base = f"s_{new_token()}_{int(time.time()*1000)}"
    cover_task = asyncio.create_task(asyncio.to_thread(make_audio_thumb, cover_url, f"{base}c")) if cover_url else None
    thumb_path = None
    try:
        path = await asyncio.to_thread(download_song_file, query, base)
        if cover_task:
            try: thumb_path = await cover_task
            except Exception: thumb_path = None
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
                if thumb_file: thumb_file.close()
            except Exception:
                pass
    except Exception as e:
        logger.exception(e)
        return False
    finally:
        if thumb_path: rm(thumb_path)
        cleanup_base(base)

async def send_history(context, user_id, chat_id):
    rows = get_history(user_id)
    if not rows:
        m = await context.bot.send_message(chat_id, box("🔵 آهنگ‌های من", "هنوز آهنگی نفرستادی. 🎧\nیه ویس یا اسم بفرست تا ذخیره بشه. 👇"), parse_mode="HTML")
        await nav_push(user_id, m.message_id)
        return
    await clear_nav(context, user_id, chat_id)
    m = await context.bot.send_message(chat_id, format_history_text(rows), reply_markup=build_history_keyboard(rows, user_id), parse_mode="HTML")
    await nav_push(user_id, m.message_id)

async def send_favs(context, user_id, chat_id):
    rows = get_favs(user_id)
    await clear_nav(context, user_id, chat_id)
    if not rows:
        m = await context.bot.send_message(chat_id, box("🔵 علاقه‌مندی‌ها", "هنوز علاقه‌مندی نداری. از لیست آهنگ‌ها روی 🤍 بزن. 👇"), parse_mode="HTML")
