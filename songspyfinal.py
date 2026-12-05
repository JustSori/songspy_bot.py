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

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ReplyParameters, LinkPreviewOptions, ReplyKeyboardMarkup, KeyboardButton
from telegram.ext import Application, CommandHandler, MessageHandler, CallbackQueryHandler, ContextTypes, filters
try:
    from telegram.ext import ChannelPostHandler
except Exception:
    ChannelPostHandler = None
from telegram.error import BadRequest, Forbidden
from shazamio import Shazam
try:
    from shazamio import Serialize
except Exception:
    Serialize = None

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_IDS = [int(x) for x in os.getenv("ADMIN_ID", "0").split(",") if x.strip().isdigit()]
FORCE_CHANNEL = os.getenv("FORCE_CHANNEL", "").strip()
BOT_NAME = os.getenv("BOT_NAME", "MusicYab")
DAILY_LIMIT = int(os.getenv("DAILY_LIMIT", "20"))
MAX_BYTES = 49 * 1024 * 1024
PENDING_TTL = 1800
JUNK_EXT = (".part", ".json", ".ytdl", ".tmp")

if not BOT_TOKEN or len(BOT_TOKEN) < 20:
    raise ValueError("BOT_TOKEN را در Environment ست کن")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
os.makedirs("temp", exist_ok=True)

con = sqlite3.connect("users.db", check_same_thread=False)
db_lock = Lock()
with db_lock:
    con.execute("CREATE TABLE IF NOT EXISTS users (user_id INTEGER PRIMARY KEY, username TEXT DEFAULT '', name TEXT DEFAULT '', lang TEXT DEFAULT 'fa', joined_at INTEGER DEFAULT 0, start_count INTEGER DEFAULT 0)")
    con.execute("CREATE TABLE IF NOT EXISTS history (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, file_id TEXT DEFAULT '', track TEXT DEFAULT '', performer TEXT DEFAULT '', file_name TEXT DEFAULT '', thumb_id TEXT DEFAULT '', duration INTEGER DEFAULT 0, effect TEXT DEFAULT '', title TEXT DEFAULT '', artist TEXT DEFAULT '', cover TEXT DEFAULT '', url TEXT DEFAULT '', created INTEGER DEFAULT 0)")
    con.execute("CREATE TABLE IF NOT EXISTS favorites (user_id INTEGER, hist_id INTEGER, created INTEGER, PRIMARY KEY (user_id, hist_id))")
    con.execute("CREATE TABLE IF NOT EXISTS feedback (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, ftype TEXT, text TEXT, rate INTEGER DEFAULT 0, created INTEGER)")
    con.execute("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, file_id TEXT, ftype TEXT)")
    con.execute("CREATE TABLE IF NOT EXISTS bans (user_id INTEGER PRIMARY KEY, reason TEXT, created INTEGER DEFAULT 0)")
    con.execute("CREATE TABLE IF NOT EXISTS stats (key TEXT PRIMARY KEY, value INTEGER DEFAULT 0)")
    con.execute("INSERT OR IGNORE INTO stats VALUES ('processed', 0)")
    con.execute("CREATE TABLE IF NOT EXISTS effect_stats (effect TEXT PRIMARY KEY, count INTEGER DEFAULT 0)")
    con.commit()
    try:
        cols = [r[1] for r in con.execute("PRAGMA table_info(history)").fetchall()]
        for c in ["file_id","track","performer","file_name","thumb_id","duration","effect","title","artist","cover","url"]:
            if c not in cols:
                con.execute(f"ALTER TABLE history ADD COLUMN {c} TEXT DEFAULT ''")
        con.commit()
    except Exception as e:
        logger.error(e)

pending = {}
timers = {}
support_wait = set()
feedback_wait = {}
broadcast_wait = set()
user_files = {}
user_nav = {}
processing = set()
URL_RE = re.compile(r'https?://[^\s]+')

SUFFIX = {"slowed":"(slowed)","slowed_reverb":"(slowed + reverb)","speedup":"(sped up)","nightcore":"(nightcore)","bass":"(bass boosted)","reverb":"(reverb)","8d":"(8d audio)"}
EFFECT_EMOJI = {"slowed":"🐌","slowed_reverb":"🎧","speedup":"⚡️","nightcore":"🌃","bass":"🔊","reverb":"🌊","8d":"🎩"}
EFFECT_FA = {"slowed":"Slowed","slowed_reverb":"Slowed + Reverb","speedup":"Speed Up","nightcore":"Nightcore","bass":"Bass Boost","reverb":"Reverb","8d":"8D"}
FILTERS = {
    "slowed": "asetrate=44100*0.85,aresample=44100,volume=6dB,alimiter=limit=0.95",
    "slowed_reverb": "asetrate=44100*0.85,aresample=44100,aecho=0.8:0.7:60:0.3,volume=6dB,alimiter=limit=0.95,aresample=44100",
    "speedup": "asetrate=44100*1.25,aresample=44100,volume=3dB,alimiter=limit=0.95",
    "nightcore": "asetrate=44100*1.25,aresample=44100,volume=3dB,alimiter=limit=0.95",
    "bass": "bass=g=12:f=110:w=0.6,aresample=44100,volume=4dB,alimiter=limit=0.95",
    "reverb": "aecho=0.8:0.9:1000:0.3,aresample=44100,volume=5dB,alimiter=limit=0.95",
    "8d": "aformat=channel_layouts=stereo,apulsator=hz=0.125,volume=3dB,alimiter=limit=0.95"
}
DURATION_FACTOR = {"slowed":1/0.85,"slowed_reverb":1/0.85,"speedup":1/1.25,"nightcore":1/1.25,"bass":1.0,"reverb":1.0,"8d":1.0}

T = {
    "fa": {
        "welcome": "سلام {name} 👋\n\nبه <b>{bot}</b> خوش اومدی 🎧\n\n🎤 ویس بفرست تا تشخیص بدم\n🔎 اسم آهنگ بنویس تا دانلود کنم\n🔗 لینک بفرست تا دانلود کنم\n🎛 فایل موزیک بفرست تا افکت بزنم\n\n👇 از دکمه‌ها استفاده کن:",
        "help": "📖 <b>راهنما</b>\n\n1️⃣ یه موزیک بفرست و افکت انتخاب کن\n2️⃣ ویس ۱۰ تا ۶۰ ثانیه‌ای بفرست تا تشخیص بدم\n3️⃣ اسم آهنگ + خواننده بنویس تا دانلود کنم\n\n📌 کامندها:\n/start شروع\n/profile پروفایل\n/mysongs آهنگ‌های من\n/favs علاقه‌مندی‌ها\n/effects افکت‌ها",
        "detect_hint": "یه ویس ۱۰ تا ۶۰ ثانیه‌ای بفرست 🎤",
        "search_hint": "اسم آهنگ + خواننده رو بفرست. مثال:\n<code>شادمهر خیالی نیست</code>",
        "listening": "🎧 دارم گوش می‌دم... ⏳",
        "searching": "🔍 دارم جست‌وجو می‌کنم... ⏳",
        "notfound": "😕 چیزی پیدا نکردم. واضح‌تر بفرست 🎧",
        "dl_fail": "⚠️ دانلود نشد، دوباره تلاش کن 🔄",
        "no_history": "🎶 هنوز آهنگی نفرستادی. یه موزیک بفرست تا اینجا ذخیره بشه.",
        "history_title": "آهنگ‌های من",
        "support_ask": "پیامت رو بنویس تا به ادمین بفرستم 👇",
        "support_ok": "✅ پیامت به پشتیبانی رسید. زود جواب می‌دیم 🙏",
        "feedback_ask": "نظرت رو بنویس 👇\nمی‌تونی پیشنهاد، انتقاد یا امتیاز ۱ تا ۵ بدی.",
        "feedback_ok": "💌 ممنون! نظرت ثبت شد ✅",
        "lang_ok": "✅ زبان فارسی شد 🇮🇷",
        "need_join": "🔒 برای استفاده اول در کانال عضو شو 👇",
    },
    "en": {
        "welcome": "Hi {name} 👋\n\nWelcome to <b>{bot}</b> 🎧\n\n🎤 Send voice to recognize\n🔎 Type song name to download\n🔗 Send link to download\n🎛 Send music file for effects\n\n👇 Use buttons:",
        "help": "📖 <b>Help</b>\n\n1️⃣ Send music and choose effect\n2️⃣ Send 10-60s voice to recognize\n3️⃣ Type song + artist to download",
        "detect_hint": "Send a 10-60s voice 🎤",
        "search_hint": "Send song + artist. Example:\n<code>Shadmehr Khiali Nist</code>",
        "listening": "🎧 Listening... ⏳",
        "searching": "🔍 Searching... ⏳",
        "notfound": "😕 Not found. Send clearer part 🎧",
        "dl_fail": "⚠️ Download failed, try again 🔄",
        "no_history": "🎶 No songs yet. Send music.",
        "history_title": "My songs",
        "support_ask": "Write your message to admin 👇",
        "support_ok": "✅ Sent to support 🙏",
        "feedback_ask": "Write feedback 👇",
        "feedback_ok": "💌 Thanks! Saved ✅",
        "lang_ok": "✅ Language set to English 🇬🇧",
        "need_join": "🔒 Please join channel first 👇",
    }
}

def box(stage, body, footer=""):
    t = f"{stage}\n\n<blockquote>{body}</blockquote>"
    if footer:
        t += f"\n\n{footer}"
    return t

def qp(msg):
    try:
        return {"reply_parameters": ReplyParameters(message_id=msg.message_id, allow_sending_without_reply=True)}
    except Exception:
        return {}

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)

def get_lang(uid):
    try:
        with db_lock:
            r = con.execute("SELECT lang FROM users WHERE user_id=?", (uid,)).fetchone()
        return r[0] if r and r[0] in ("fa","en") else "fa"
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

def ban_user(uid, reason=""):
    with db_lock:
        con.execute("INSERT OR REPLACE INTO bans (user_id, reason, created) VALUES (?,?,?)", (uid, reason, int(time.time())))
        con.commit()

def unban_user(uid):
    with db_lock:
        con.execute("DELETE FROM bans WHERE user_id=?", (uid,))
        con.commit()

def get_bans():
    try:
        with db_lock:
            return con.execute("SELECT user_id, reason FROM bans ORDER BY created DESC").fetchall()
    except Exception:
        return []

def log_history(uid, title, artist, cover="", url=""):
    try:
        with db_lock:
            con.execute("INSERT INTO history (user_id, file_id, track, performer, file_name, thumb_id, duration, effect, title, artist, cover, url, created) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (uid, "", title or "", artist or "", "", "", 0, "", title or "", artist or "", cover or "", url or "", int(time.time())))
            con.execute("DELETE FROM history WHERE user_id=? AND id NOT IN (SELECT id FROM history WHERE user_id=? ORDER BY id DESC LIMIT 20)", (uid, uid))
            con.commit()
    except Exception as e:
        logger.error(e)

def add_history(uid, info):
    try:
        with db_lock:
            con.execute("INSERT INTO history (user_id, file_id, track, performer, file_name, thumb_id, duration, effect, title, artist, cover, url, created) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (uid, info.get("file_id",""), info.get("title","") or "music", info.get("performer","") or "نامشخص", info.get("file_name",""), info.get("thumb_id","") or "", info.get("duration",0) or 0, "", info.get("title",""), info.get("performer",""), "", "", int(time.time())))
            con.execute("DELETE FROM history WHERE user_id=? AND id NOT IN (SELECT id FROM history WHERE user_id=? ORDER BY id DESC LIMIT 20)", (uid, uid))
            con.commit()
    except Exception as e:
        logger.error(e)

def set_last_effect(uid, effect):
    try:
        with db_lock:
            con.execute("UPDATE history SET effect=? WHERE id=(SELECT id FROM history WHERE user_id=? ORDER BY created DESC LIMIT 1)", (effect, uid))
            con.commit()
    except Exception:
        pass

def get_history(uid, limit=10):
    try:
        with db_lock:
            return con.execute("SELECT id, file_id, track, performer, file_name, thumb_id, duration, effect FROM history WHERE user_id=? ORDER BY id DESC LIMIT ?", (uid, limit)).fetchall()
    except Exception:
        return []

def is_fav(uid, hid):
    try:
        with db_lock:
            return con.execute("SELECT 1 FROM favorites WHERE user_id=? AND hist_id=?", (uid, hid)).fetchone() is not None
    except Exception:
        return False

def toggle_fav(uid, hid):
    try:
        with db_lock:
            r = con.execute("SELECT 1 FROM favorites WHERE user_id=? AND hist_id=?", (uid, hid)).fetchone()
            if r:
                con.execute("DELETE FROM favorites WHERE user_id=? AND hist_id=?", (uid, hid))
                con.commit()
                return False
            con.execute("INSERT OR IGNORE INTO favorites (user_id, hist_id, created) VALUES (?,?,?)", (uid, hid, int(time.time())))
            con.commit()
            return True
    except Exception:
        return False

def get_favs(uid):
    try:
        with db_lock:
            return con.execute("SELECT h.id, h.file_id, h.track, h.performer, h.file_name, h.thumb_id, h.duration, h.effect FROM favorites f JOIN history h ON h.id=f.hist_id WHERE f.user_id=? ORDER BY f.created DESC", (uid,)).fetchall()
    except Exception:
        return []

def day_start_ts():
    d = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    return int(d.timestamp())

def today_count(uid):
    try:
        with db_lock:
            return con.execute("SELECT COUNT(*) FROM history WHERE user_id=? AND created>=? AND effect!=''", (uid, day_start_ts())).fetchone()[0] or 0
    except Exception:
        return 0

def check_limit(uid):
    if DAILY_LIMIT <= 0:
        return True, 0
    c = today_count(uid)
    return (c < DAILY_LIMIT), c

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

def get_stats():
    try:
        with db_lock:
            total = con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            starts = con.execute("SELECT SUM(start_count) FROM users").fetchone()[0] or 0
            proc = con.execute("SELECT value FROM stats WHERE key='processed'").fetchone()[0]
            return total, starts, proc
    except Exception:
        return 0, 0, 0

def get_daily_stats():
    try:
        ds = day_start_ts()
        with db_lock:
            nu = con.execute("SELECT COUNT(*) FROM users WHERE joined_at>=?", (ds,)).fetchone()[0] or 0
            songs = con.execute("SELECT COUNT(*) FROM history WHERE created>=?", (ds,)).fetchone()[0] or 0
            made = con.execute("SELECT COUNT(*) FROM history WHERE created>=? AND effect!=''", (ds,)).fetchone()[0] or 0
            active = con.execute("SELECT COUNT(DISTINCT user_id) FROM history WHERE created>=?", (ds,)).fetchone()[0] or 0
            top = con.execute("SELECT effect, COUNT(*) c FROM history WHERE created>=? AND effect!='' GROUP BY effect ORDER BY c DESC LIMIT 3", (ds,)).fetchall()
            return nu, songs, made, active, top
    except Exception:
        return 0, 0, 0, 0, []

def get_effect_stats():
    try:
        with db_lock:
            return con.execute("SELECT effect, count FROM effect_stats ORDER BY count DESC").fetchall()
    except Exception:
        return []

def inc_usage(effect):
    try:
        with db_lock:
            con.execute("UPDATE stats SET value=value+1 WHERE key='processed'")
            con.execute("INSERT OR IGNORE INTO effect_stats (effect, count) VALUES (?,0)", (effect,))
            con.execute("UPDATE effect_stats SET count=count+1 WHERE effect=?", (effect,))
            con.commit()
    except Exception:
        pass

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

def get_user_profile(uid):
    try:
        with db_lock:
            row = con.execute("SELECT username, name, start_count, joined_at FROM users WHERE user_id=?", (uid,)).fetchone()
            if not row:
                return None
            username, name, starts, joined = row
            songs = con.execute("SELECT COUNT(*) FROM history WHERE user_id=?", (uid,)).fetchone()[0] or 0
            made = con.execute("SELECT COUNT(*) FROM history WHERE user_id=? AND effect!=''", (uid,)).fetchone()[0] or 0
            top = con.execute("SELECT effect, COUNT(*) c FROM history WHERE user_id=? AND effect!='' GROUP BY effect ORDER BY c DESC LIMIT 1", (uid,)).fetchone()
            favc = con.execute("SELECT COUNT(*) FROM favorites WHERE user_id=?", (uid,)).fetchone()[0] or 0
        top_effect = top[0] if top else ""
        try:
            jdate = datetime.fromtimestamp(joined).strftime("%Y/%m/%d") if joined else "—"
        except Exception:
            jdate = "—"
        ok, tc = check_limit(uid)
        left = max(DAILY_LIMIT - tc, 0) if DAILY_LIMIT > 0 else "نامحدود"
        return {"username": username or "", "name": name or "", "starts": starts or 0, "joined": jdate, "songs": songs, "made": made, "top": top_effect, "favc": favc, "left": left}
    except Exception:
        return None

def build_profile_text(p, uid):
    if not p:
        return "هنوز پروفایلی ثبت نشده. /start رو بزن."
    fav = f"{EFFECT_EMOJI.get(p['top'],'🎧')} {EFFECT_FA.get(p['top'], p['top'])}" if p["top"] else "—"
    uname = f"@{p['username']}" if p["username"] else "—"
    body = (f"👤 نام: <b>{html.escape(str(p['name']))}</b>\n🆔 آیدی: <code>{uid}</code>\n🔗 یوزرنیم: {html.escape(uname)}\n📅 عضویت: {p['joined']}\n🎶 آهنگ‌ها: {p['songs']} | 🎧 ساخته‌ها: {p['made']}\n❤️ علاقه‌مندی‌ها: {p['favc']}\n⭐ محبوب‌ترین افکت: {fav}\n📊 سهم امروز: {p['left']}")
    return box("👤 پروفایل من", body, "👇 از دکمه‌ها استفاده کن:")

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
    cmd = ["yt-dlp", "--socket-timeout", "20", "--retries", "3", "--concurrent-fragments", "4"]
    if os.path.exists("cookies.txt"):
        cmd += ["--cookies", "cookies.txt"]
    return cmd

def download_song_file(query, base):
    tmpl = f"temp/{base}.%(ext)s"
    for src in ("ytsearch1", "scsearch1"):
        cmd = yt_base() + ["-x", "--audio-format", "mp3", "--no-playlist", "--quiet", "--no-warnings", "--max-filesize", "48M", "-o", tmpl, f"{src}:{query}"]
        run_cmd(cmd, 100)
        for f in glob.glob(f"temp/{base}.*"):
            if f.endswith(".mp3") and os.path.exists(f) and os.path.getsize(f) > 0:
                return f
        cleanup_base(base)
    return ""

def download_video_file(url, base):
    tmpl = f"temp/{base}.%(ext)s"
    cmd = yt_base() + ["-f", "best[height<=720][filesize<48M]/best[filesize<48M]/best", "--no-playlist", "--quiet", "--no-warnings", "--max-filesize", "48M", "-o", tmpl, url]
    run_cmd(cmd, 150)
    cands = [c for c in glob.glob(f"temp/{base}.*") if not c.endswith((".part", ".json", ".ytdl"))]
    for ext in (".mp4", ".mkv", ".webm", ".mov"):
        for f in cands:
            if f.endswith(ext):
                return f
    return cands[0] if cands else ""

def download_audio_link(url, base):
    tmpl = f"temp/{base}.%(ext)s"
    cmd = yt_base() + ["-x", "--audio-format", "mp3", "--no-playlist", "--quiet", "--no-warnings", "--max-filesize", "48M", "-o", tmpl, url]
    run_cmd(cmd, 150)
    cands = [c for c in glob.glob(f"temp/{base}.*") if not c.endswith((".part", ".json", ".ytdl"))]
    for f in cands:
        if f.endswith(".mp3"):
            return f
    return cands[0] if cands else ""

def http_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode())

def spotify_to_query(url):
    try:
        d = http_json(f"https://open.spotify.com/oembed?url={quote_plus(url)}")
        q = f"{d.get('title','')} {d.get('author_name','')}".strip()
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
        raw = f"temp/cov_{tag}.jpg"
        fixed = f"temp/cov_{tag}_th.jpg"
        if not fetch_cover_sync(cover_url, raw):
            return None
        run_cmd(["ffmpeg","-y","-i",raw,"-vf","scale=320:320:force_original_aspect_ratio=increase,crop=320:320","-q:v","9",fixed], 20)
        if os.path.exists(fixed) and 0 < os.path.getsize(fixed) < 200*1024:
            rm(raw)
            return fixed
        if os.path.exists(raw) and 0 < os.path.getsize(raw) < 200*1024:
            rm(fixed)
            return raw
        rm(raw); rm(fixed)
        return None
    except Exception:
        return None

def _cover_from_obj(t):
    try:
        if isinstance(t, dict):
            return ((t.get("images") or {}).get("coverart","") or "")
        imgs = getattr(t, "images", None)
        if isinstance(imgs, dict):
            return imgs.get("coverart","") or ""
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
                    return {"title": getattr(t,"title","نامشخص") or "نامشخص", "artist": getattr(t,"subtitle","نامشخص") or "نامشخص", "cover": _cover_from_obj(t), "url": getattr(t,"url","") or ""}
            except Exception as e:
                logger.error(e)
        if isinstance(out, dict) and out.get("track"):
            t = out["track"]
            return {"title": t.get("title","نامشخص"), "artist": t.get("subtitle","نامشخص"), "cover": (t.get("images") or {}).get("coverart",""), "url": t.get("url","")}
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
                        title = t.get("title",""); artist = t.get("subtitle","") or t.get("artist","")
                    else:
                        title = getattr(t,"title","") or ""; artist = getattr(t,"subtitle","") or getattr(t,"artist","") or ""
                    if title:
                        out.append((title, artist))
                return out
            res = await sh.search_track(text, limit=limit)
            hits = (res or {}).get("tracks", {}).get("hits", [])
            for h in hits:
                d = h.get("heading", {}) or {}
                if d.get("title"):
                    out.append((d.get("title",""), d.get("subtitle","")))
    except Exception as e:
        logger.error(f"search: {e}")
    return out

def find_url(text):
    m = URL_RE.search(text or "")
    return m.group(0).strip().rstrip(').,]}"\'') if m else None

def get_start_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("👤 پروفایل من", callback_data="show_profile")],
        [InlineKeyboardButton("🎶 آهنگ‌های من", callback_data="show_history"), InlineKeyboardButton("❤️ علاقه‌مندی‌ها", callback_data="show_favs")],
        [InlineKeyboardButton("📖 راهنما", callback_data="show_help")],
        [InlineKeyboardButton("🎧 مشاهده افکت‌ها", callback_data="show_effects")],
    ])

def get_main_menu(lang="fa"):
    if lang == "en":
        return ReplyKeyboardMarkup([[KeyboardButton("🎧 Detect")],[KeyboardButton("🔎 Search"), KeyboardButton("📜 History")],[KeyboardButton("📖 Help"), KeyboardButton("🌐 Language")],[KeyboardButton("💬 Support"), KeyboardButton("💡 Feedback")]], resize_keyboard=True, is_persistent=True)
    return ReplyKeyboardMarkup([[KeyboardButton("🎧 تشخیص آهنگ")],[KeyboardButton("🔎 جست‌وجوی آهنگ"), KeyboardButton("📜 تاریخچه")],[KeyboardButton("📖 راهنما"), KeyboardButton("🌐 زبان / Language")],[KeyboardButton("💬 پشتیبانی"), KeyboardButton("💡 نظر / پیشنهاد")]], resize_keyboard=True, is_persistent=True)

def get_buttons():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🐌 Slowed", callback_data="prev_slowed"), InlineKeyboardButton("🎧 Slowed + Reverb", callback_data="prev_slowed_reverb")],
        [InlineKeyboardButton("🌃 Nightcore", callback_data="prev_nightcore"), InlineKeyboardButton("⚡️ Speed Up", callback_data="prev_speedup")],
        [InlineKeyboardButton("🔊 Bass Boost", callback_data="prev_bass"), InlineKeyboardButton("🌊 Reverb", callback_data="prev_reverb")],
        [InlineKeyboardButton("🎩 8D Audio", callback_data="prev_8d")],
        [InlineKeyboardButton("❌ انصراف", callback_data="cancel_action")],
    ])

def get_quality_keyboard(effect):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🟢 کیفیت 128 | حجم کم", callback_data=f"go_{effect}_128")],
        [InlineKeyboardButton("🟡 کیفیت 192 | استاندارد", callback_data=f"go_{effect}_192")],
        [InlineKeyboardButton("🔴 کیفیت 320 | حداکثر", callback_data=f"go_{effect}_320")],
        [InlineKeyboardButton("🔙 بازگشت", callback_data="back_effects")],
    ])

def get_after_full_buttons(bot_username):
    share_url = f"https://t.me/share/url?url=https://t.me/{bot_username}&text=این موزیک را با افکت گوش کنید 🎧"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("↗️ اشتراک‌گذاری", url=share_url)],
        [InlineKeyboardButton("🎶 اعمال افکت دیگر", callback_data="back_effects")],
        [InlineKeyboardButton("🎧 فایل جدید", callback_data="new_song")],
    ])

def get_profile_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🎶 آهنگ‌های من", callback_data="show_history")],
        [InlineKeyboardButton("❤️ علاقه‌مندی‌ها", callback_data="show_favs")],
        [InlineKeyboardButton("🎧 مشاهده افکت‌ها", callback_data="show_effects")],
        [InlineKeyboardButton("❌ بستن", callback_data="cancel_action")],
    ])

def get_lang_keyboard():
    return InlineKeyboardMarkup([[InlineKeyboardButton("🇮🇷 فارسی", callback_data="lang_fa"), InlineKeyboardButton("🇬🇧 English", callback_data="lang_en")]])

def get_feedback_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💡 پیشنهاد", callback_data="fb_suggest"), InlineKeyboardButton("📝 انتقاد", callback_data="fb_critic")],
        [InlineKeyboardButton("⭐ امتیاز 5-1 (عدد بفرست)", callback_data="fb_rate")],
        [InlineKeyboardButton("◀️ بستن", callback_data="cancel_action")],
    ])

def get_admin_panel():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 آمار کلی", callback_data="admin_stats")],
        [InlineKeyboardButton("📅 آمار امروز", callback_data="admin_daily")],
        [InlineKeyboardButton("🎯 تحلیل افکت‌ها", callback_data="admin_effects")],
        [InlineKeyboardButton("👥 لیست کاربران", callback_data="admin_users:0")],
        [InlineKeyboardButton("⛔ لیست بن", callback_data="admin_bans")],
        [InlineKeyboardButton("📣 ارسال همگانی", callback_data="admin_broadcast")],
        [InlineKeyboardButton("◀️ بستن", callback_data="cancel_action")],
    ])

def get_cancel_keyboard():
    return InlineKeyboardMarkup([[InlineKeyboardButton("❌ انصراف", callback_data="cancel_broadcast")]])

def build_history_keyboard(rows, uid):
    kb = []
    for (hid, fid, track, perf, fn, th, dur, eff) in rows:
        em = EFFECT_EMOJI.get(eff, "🎵") if eff else "🎵"
        heart = "❤️" if is_fav(uid, hid) else "🤍"
        kb.append([InlineKeyboardButton(f"{em} {str(track)[:22]}", callback_data=f"hist_{hid}"), InlineKeyboardButton(heart, callback_data=f"fav_{hid}")])
    kb.append([InlineKeyboardButton("❌ انصراف", callback_data="cancel_action")])
    return InlineKeyboardMarkup(kb)

def format_history_text(rows):
    lines = []
    for i, (hid, fid, track, perf, fn, th, dur, eff) in enumerate(rows, 1):
        if eff:
            fa = EFFECT_FA.get(eff, eff); em = EFFECT_EMOJI.get(eff, "🎧")
            lines.append(f"{i}. {em} <b>{html.escape(str(track))}</b>\n👤 {html.escape(str(perf))}\n🎛 افکت: {fa}")
        else:
            lines.append(f"{i}. 🎵 <b>{html.escape(str(track))}</b>\n👤 {html.escape(str(perf) or '—')}")
    head = "🎶 <b>آهنگ‌های من</b>\n\nبرای انتخاب روی اسم بزن، برای علاقه‌مندی روی 🤍 بزن.\n\n"
    return box("🎶 آهنگ‌های من", head + "\n\n".join(lines) if lines else "خالیه")

def format_fav_text(rows):
    if not rows:
        return "❤️ هنوز چیزی به علاقه‌مندی‌ها اضافه نکردی."
    lines = []
    for i, (hid, fid, track, perf, fn, th, dur, eff) in enumerate(rows, 1):
        em = EFFECT_EMOJI.get(eff, "🎵") if eff else "🎵"
        lines.append(f"{i}. {em} <b>{html.escape(str(track))}</b>\n👤 {html.escape(str(perf))}")
    return box("❤️ علاقه‌مندی‌ها", "\n\n".join(lines))

def format_daily_text():
    nu, songs, made, active, top = get_daily_stats()
    t = "\n".join([f"{EFFECT_EMOJI.get(e,'🎧')} {EFFECT_FA.get(e,e)}: {c}" for e, c in top]) if top else "هنوز فعالیتی ثبت نشده."
    return box("📅 آمار امروز", f"🆕 کاربران جدید: {nu}\n🎶 آهنگ امروز: {songs}\n🎧 خروجی امروز: {made}\n🔥 کاربران فعال: {active}\n\n⭐ تاپ امروز:\n{t}")

def build_names(info, effect):
    suffix = SUFFIX.get(effect, effect)
    orig = (info.get("title") or os.path.splitext(info.get("file_name","music"))[0]).strip() or "music"
    return f"{orig} {suffix}", info.get("performer") or orig, f"{orig} {suffix}.mp3"

def build_caption(info, src_url, bot_username):
    t = html.escape(f"{info['title']} — {info['artist']}")
    body = f"<b>{t}</b>"
    footer = f"🔵 @{bot_username}"
    if src_url:
        footer += f" | <a href=\"{html.escape(src_url, quote=True)}\">source</a>"
    return box("🎧", body, footer)

def song_markup(key, info):
    qenc = quote_plus(f"{info['title']} {info['artist']}")
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Google", url=f"https://www.google.com/search?q={qenc}"), InlineKeyboardButton("YouTube", url=f"https://music.youtube.com/search?q={qenc}"), InlineKeyboardButton("Spotify", url=f"https://open.spotify.com/search/{qenc}")],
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

async def try_delete(context, chat_id, msg_id):
    try:
        await context.bot.delete_message(chat_id, msg_id)
    except Exception:
        pass

async def clear_nav(uid, chat_id, context, keep_id=None):
    lst = user_nav.get(uid, [])
    for mid in lst:
        if keep_id and mid == keep_id:
            continue
        try:
            await context.bot.delete_message(chat_id, mid)
        except Exception:
            pass
    user_nav[uid] = [keep_id] if keep_id else []

async def nav_push(uid, mid):
    lst = user_nav.get(uid, [])
    lst.append(mid)
    user_nav[uid] = lst[-5:]

def is_group_chat(update: Update):
    try:
        return update.effective_chat.type in ("group","supergroup")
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
    if msg.document and (msg.document.mime_type or "").startswith(("audio/","video/")):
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

async def check_join(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not FORCE_CHANNEL:
        return True
    chat = update.effective_chat
    if chat and chat.type in ("group","supergroup","channel"):
        return True
    u = update.effective_user
    if not u:
        return True
    try:
        m = await context.bot.get_chat_member(FORCE_CHANNEL, u.id)
        if m.status in ("member","administrator","creator"):
            return True
    except Exception:
        return True
    lang = get_lang(u.id)
    ch = FORCE_CHANNEL.replace("@","")
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("🔔 Channel", url=f"https://t.me/{ch}")],[InlineKeyboardButton("✅ عضو شدم", callback_data="check_join")]])
    if update.effective_message:
        try:
            await update.effective_message.reply_text(box("🔵", T[lang]["need_join"]), parse_mode="HTML", reply_markup=kb, **qp(update.effective_message))
        except Exception:
            pass
    return False

async def send_mp3_auto(chat_id, query, context, reply_to_msg, title=None, performer=None, markup=None, cover_url=None):
    raw_title = (title or query)[:60]
    raw_perf = performer or ""
    show = f"{raw_title} — {raw_perf}" if raw_perf else raw_title
    caption = f"🎧 <b>{html.escape(show)}</b>\n\n🔵 @{context.bot.username}"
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
    thumb_path = await asyncio.to_thread(make_audio_thumb, cover_url, f"{base}c") if cover_url else None
    try:
        path = await asyncio.to_thread(download_song_file, query, base)
        if not path or not os.path.exists(path):
            return False
        if os.path.getsize(path) > MAX_BYTES:
            return False
        thumb_file = open(thumb_path, "rb") if thumb_path and os.path.exists(thumb_path) else None
        try:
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

async def send_profile(uid, chat_id, context, from_cb=False, message=None):
    p = get_user_profile(uid)
    txt = build_profile_text(p, uid)
    if from_cb and message is not None:
        await safe_delete(message)
    await clear_nav(uid, chat_id, context)
    m = await context.bot.send_message(chat_id, txt, reply_markup=get_profile_keyboard(), parse_mode="HTML")
    await nav_push(uid, m.message_id)

async def send_history(uid, chat_id, context):
    rows = get_history(uid, 10)
    await clear_nav(uid, chat_id, context)
    if not rows:
        m = await context.bot.send_message(chat_id, box("🎶", html.escape(tr(uid, "no_history"))), parse_mode="HTML")
        await nav_push(uid, m.message_id)
        return
    m = await context.bot.send_message(chat_id, format_history_text(rows), reply_markup=build_history_keyboard(rows, uid), parse_mode="HTML")
    await nav_push(uid, m.message_id)

async def send_favs(uid, chat_id, context):
    rows = get_favs(uid)
    await clear_nav(uid, chat_id, context)
    if not rows:
        m = await context.bot.send_message(chat_id, "❤️ هنوز علاقه‌مندی نداری. از لیست آهنگ‌ها روی 🤍 بزن.")
        await nav_push(uid, m.message_id)
        return
    m = await context.bot.send_message(chat_id, format_fav_text(rows), reply_markup=build_history_keyboard(rows, uid), parse_mode="HTML")
    await nav_push(uid, m.message_id)

async def extract_cover_from_input(in_path, tag):
    out = f"temp/thumb_embed_{tag}.jpg"
    cmd = ["ffmpeg","-y","-i",in_path,"-map","0:v","-vframes","1","-q:v","5",out]
    try:
        p = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        await p.communicate()
    except Exception:
        return None
    if os.path.exists(out) and os.path.getsize(out) > 0:
        return out
    rm(out)
    return None

async def make_thumb_ptb(context, info, tag, in_path=None):
    raw = f"temp/thumb_raw_{tag}.jpg"
    fixed = f"temp/thumb_{tag}.jpg"
    try:
        src = None
        if info.get("thumb_id"):
            try:
                tf = await context.bot.get_file(info["thumb_id"])
                await tf.download_to_drive(raw)
                src = raw
            except Exception:
                src = None
        if not src and in_path and os.path.exists(in_path):
            ext = await extract_cover_from_input(in_path, tag)
            if ext:
                await asyncio.to_thread(run_cmd, ["ffmpeg","-y","-i",ext,"-vf","scale=320:320:force_original_aspect_ratio=increase,crop=320:320","-q:v","9",fixed], 20)
                rm(ext); rm(raw)
                if os.path.exists(fixed) and 0 < os.path.getsize(fixed) < 200*1024:
                    return fixed
                return None
            return None
        if not src or not os.path.exists(src):
            return None
        await asyncio.to_thread(run_cmd, ["ffmpeg","-y","-i",src,"-vf","scale=320:320:force_original_aspect_ratio=increase,crop=320:320","-q:v","9",fixed], 20)
        if os.path.exists(fixed) and 0 < os.path.getsize(fixed) < 200*1024:
            rm(raw)
            return fixed
        return None
    except Exception:
        return None

async def animate_progress(message, effect, bitrate, stop_event: asyncio.Event):
    emoji = EFFECT_EMOJI.get(effect, "🎧")
    fa = EFFECT_FA.get(effect, effect)
    spinners = ["⠋","⠙","⠹","⠸","⠼","⠴","⠦","⠧","⠇","⠏"]
    i = 0
    total = 12
    while not stop_event.is_set():
        pct = min(5 + i*4, 97)
        filled = int(pct/100*total)
        bar = "▰"*filled + "▱"*(total-filled)
        spin = spinners[i % len(spinners)]
        txt = f"{emoji} <b>در حال ساخت آهنگ...</b> {spin}\n\n<blockquote>🎛 افکت: <b>{fa}</b>\n📀 کیفیت: <b>{bitrate}kbps</b></blockquote>\n\n{bar}  <b>{pct}٪</b>\n\n🎶 لطفا صبر کنید..."
        try:
            await message.edit_text(txt, parse_mode="HTML")
        except Exception:
            pass
        i += 1
        await asyncio.sleep(0.6)
    try:
        full = "▰"*total
        await message.edit_text(f"✅ <b>تکمیل شد!</b> 🎉\n\n{full}  <b>۱۰۰٪</b>\n\n🎧 در حال ارسال...", parse_mode="HTML")
    except Exception:
        pass

async def process_effect(context, chat_id, user_id, status_msg, info, effect, bitrate):
    if user_id in processing:
        try:
            await status_msg.edit_text("⏳ یه پردازش در حال انجامه، صبر کن تموم بشه بعد دوباره بزن.")
        except Exception:
            pass
        return
    processing.add(user_id)
    tag = f"{user_id}_{int(time.time())}"
    in_path = f"temp/in_{tag}.mp3"
    out_path = f"temp/out_{tag}.mp3"
    thumb_path = None
    stop = asyncio.Event()
    anim = asyncio.create_task(animate_progress(status_msg, effect, bitrate, stop))
    try:
        f = await context.bot.get_file(info["file_id"])
        await f.download_to_drive(in_path)
        thumb_path = await make_thumb_ptb(context, info, tag, in_path)
        filt = FILTERS[effect]
        if thumb_path and os.path.exists(thumb_path):
            cmd = ["ffmpeg","-y","-i",in_path,"-i",thumb_path,"-filter:a",filt,"-map","0:a","-map","1:v","-c:a","libmp3lame","-b:a",f"{bitrate}k","-c:v","mjpeg","-disposition:v","attached_pic","-id3v2_version","3","-write_id3v2","1",out_path]
        else:
            cmd = ["ffmpeg","-y","-i",in_path,"-filter:a",filt,"-c:a","libmp3lame","-b:a",f"{bitrate}k","-id3v2_version","3",out_path]
        p = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        await p.communicate()
        if not os.path.exists(out_path) or os.path.getsize(out_path) == 0:
            stop.set(); await anim
            await status_msg.edit_text("❌ خطا در پردازش فایل. لطفا فایل دیگری بفرستید.")
            rm(in_path); rm(out_path)
            return
        title, performer, fname = build_names(info, effect)
        dur = int((info.get("duration") or 0) * DURATION_FACTOR.get(effect, 1.0))
        inc_usage(effect)
        set_last_effect(user_id, effect)
        stop.set(); await anim
        await asyncio.sleep(0.4)
        try:
            await status_msg.delete()
        except Exception:
            pass
        await clear_nav(user_id, chat_id, context)
        me = await context.bot.get_me()
        thumb_file = open(thumb_path, "rb") if thumb_path and os.path.exists(thumb_path) else None
        try:
            with open(out_path, "rb") as af:
                await context.bot.send_audio(chat_id, audio=af, title=title[:60], performer=performer[:60], duration=dur if dur>0 else None, thumbnail=thumb_file, caption=f"{EFFECT_EMOJI.get(effect,'🎧')} <b>{html.escape(title)}</b>\n👤 {html.escape(performer)}", parse_mode="HTML", reply_markup=get_after_full_buttons(me.username))
        finally:
            try:
                if thumb_file:
                    thumb_file.close()
            except Exception:
                pass
    except Exception as e:
        stop.set()
        try:
            await anim
        except Exception:
            pass
        try:
            await status_msg.edit_text(f"❌ خطا: {html.escape(str(e)[:200])}", parse_mode="HTML")
        except Exception:
            pass
    finally:
        processing.discard(user_id)
        rm(in_path); rm(out_path); rm(thumb_path); rm(f"temp/thumb_raw_{tag}.jpg"); rm(f"temp/thumb_embed_{tag}.jpg"); rm(f"temp/thumb_{tag}.jpg")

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
    txt = T[lang]["welcome"].format(name=html.escape(u.first_name or ""), bot=html.escape(BOT_NAME))
    await clear_nav(u.id, update.effective_chat.id, context)
    m = await msg.reply_text(box("🎧 خوش آمدید!", txt, "👇 از دکمه‌ها استفاده کن:"), parse_mode="HTML", reply_markup=get_start_keyboard(), **qp(msg))
    await nav_push(u.id, m.message_id)

async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    if not u:
        return
    lang = get_lang(u.id)
    await update.effective_message.reply_text(box("📖", T[lang]["help"]), parse_mode="HTML", reply_markup=get_start_keyboard(), **qp(update.effective_message))

async def cmd_profile(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    if not u or is_banned(u.id):
        return
    add_user(u)
    await send_profile(u.id, update.effective_chat.id, context)

async def cmd_mysongs(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    if not u:
        return
    await send_history(u.id, update.effective_chat.id, context)

async def cmd_effects(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    if not u or is_banned(u.id):
        return
    if u.id not in user_files:
        rows = get_history(u.id, 1)
        if rows:
            hid, fid, track, perf, fn, th, dur, eff = rows[0]
            if fid:
                user_files[u.id] = {"file_id": fid, "title": track, "performer": perf, "file_name": fn or "music.mp3", "thumb_id": th or None, "duration": dur or 0}
            else:
                await update.effective_message.reply_text("🎧 اول یه موزیک بفرست، یا اسم آهنگ بنویس تا دانلود کنم.")
                return
        else:
            await update.effective_message.reply_text("اول یک موزیک بفرست 🎧")
            return
    await clear_nav(u.id, update.effective_chat.id, context)
    m = await update.effective_message.reply_text("🎛 یک افکت انتخاب کن:", reply_markup=get_buttons())
    await nav_push(u.id, m.message_id)

async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id not in ADMIN_IDS:
        return
    await update.effective_message.reply_text(box("👑 پنل مدیریت", "پنل ادمین 👇"), parse_mode="HTML", reply_markup=get_admin_panel())

async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id not in ADMIN_IDS:
        return
    total, starts, proc = get_stats()
    await update.effective_message.reply_text(box("📊 آمار کلی", f"👥 کاربران: {total}\n🚀 استارت‌ها: {starts}\n🎧 پردازش‌ها: {proc}"), parse_mode="HTML")

async def cmd_today(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id not in ADMIN_IDS:
        return
    await update.effective_message.reply_text(format_daily_text(), parse_mode="HTML")

async def on_admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id not in ADMIN_IDS:
        return
    txt = (update.effective_message.text or "").strip()
    parts = txt.split()
    if txt.startswith("/ban") and len(parts) >= 2 and parts[1].isdigit():
        ban_user(int(parts[1]), " ".join(parts[2:]))
        processing.discard(int(parts[1]))
        await update.effective_message.reply_text(f"⛔ {parts[1]} بن شد.")
    elif txt.startswith("/unban") and len(parts) >= 2 and parts[1].isdigit():
        unban_user(int(parts[1]))
        await update.effective_message.reply_text(f"✅ {parts[1]} آنبن شد.")
    elif txt.startswith("/banlist"):
        rows = get_bans()
        if not rows:
            await update.effective_message.reply_text("لیست بن خالیه.")
        else:
            t = "\n".join([f"⛔ <code>{u}</code> — {html.escape(r or '—')}" for u, r in rows])
            await update.effective_message.reply_text(box("⛔ لیست بن", t), parse_mode="HTML")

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
    if msg.document and not (msg.document.mime_type or "").startswith(("audio/","video/")):
        return
    lang = get_lang(uid)
    status = await msg.reply_text(box("🔵", html.escape(T[lang]["listening"])), parse_mode="HTML", **qp(msg))
    base = f"r_{new_token()}_{int(time.time()*1000)}"
    in_path = f"temp/{base}_in"
    wav_path = f"temp/{base}.wav"
    try:
        tgfile = await fobj.get_file()
        await tgfile.download_to_drive(in_path)
        await asyncio.to_thread(run_cmd, ["ffmpeg","-y","-i",in_path,"-t","45","-vn","-ar","44100","-ac","2",wav_path], 60)
        if not os.path.exists(wav_path):
            wav_path = in_path
        info = await recognize(wav_path)
        await safe_delete(status)
        if not info:
            await msg.reply_text(box("🔵", html.escape(T[lang]["notfound"])), parse_mode="HTML", **qp(msg))
            return
        log_history(uid, info["title"], info["artist"], info.get("cover",""), info.get("url",""))
        key = new_token()
        register(key, {"title": info["title"], "artist": info["artist"], "cover": info.get("cover",""), "url": info.get("url","")})
        cap = build_caption(info, info.get("url",""), context.bot.username)
        if info.get("cover"):
            try:
                await msg.reply_photo(photo=info["cover"], caption=cap, parse_mode="HTML", reply_markup=song_markup(key, info), has_spoiler=True, **qp(msg))
            except Exception:
                await msg.reply_text(cap, parse_mode="HTML", reply_markup=song_markup(key, info), link_preview_options=NO_PREVIEW, **qp(msg))
        else:
            await msg.reply_text(cap, parse_mode="HTML", reply_markup=song_markup(key, info), link_preview_options=NO_PREVIEW, **qp(msg))
        await send_mp3_auto(cid, f"{info['title']} {info['artist']}", context, msg, title=info["title"], performer=info["artist"], markup=audio_markup(key), cover_url=info.get("cover",""))
    except Exception as e:
        logger.exception(e)
        try:
            await safe_delete(status)
        except Exception:
            pass
    finally:
        rm(in_path); rm(wav_path); cleanup_base(base)

async def do_effect_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    u = update.effective_user
    if not u or not msg:
        return
    uid = u.id
    if is_banned(uid):
        await msg.reply_text("⛔ شما از استفاده از بات محروم شده‌اید.")
        return
    if uid in processing:
        await msg.reply_text("⏳ صبر کن پردازش قبلی تموم بشه بعد فایل جدید بفرست.")
        return
    fl = msg.audio or msg.document
    if not fl:
        return
    if msg.document and not (msg.document.mime_type or "").startswith("audio"):
        await msg.reply_text("⚠️ لطفا فقط فایل صوتی / موزیک بفرستید.")
        return
    info = {"file_id": fl.file_id, "title": getattr(fl,"title",None) or (msg.audio.title if msg.audio else None), "performer": getattr(fl,"performer",None) or (msg.audio.performer if msg.audio else None), "file_name": getattr(fl,"file_name",None) or "music.mp3", "thumb_id": None, "duration": getattr(fl,"duration",0) or 0}
    if msg.audio and msg.audio.thumbnail:
        info["thumb_id"] = msg.audio.thumbnail.file_id
    elif msg.document and msg.document.thumbnail:
        info["thumb_id"] = msg.document.thumbnail.file_id
    if not info["title"]:
        info["title"] = os.path.splitext(info["file_name"])[0]
    user_files[uid] = info
    add_history(uid, info)
    await clear_nav(uid, msg.chat_id, context)
    m = await msg.reply_text(box("🎵 فایل دریافت شد", f"<b>{html.escape(str(info['title']))}</b>\n👤 {html.escape(str(info['performer'] or 'نامشخص'))}\n\n🎛 حالا یک افکت انتخاب کن:"), reply_markup=get_buttons(), parse_mode="HTML", **qp(msg))
    await nav_push(uid, m.message_id)

async def do_search_and_send(update: Update, context: ContextTypes.DEFAULT_TYPE, query: str):
    msg = update.effective_message
    u = update.effective_user
    if not u or not msg:
        return
    uid = u.id
    cid = update.effective_chat.id
    lang = get_lang(uid)
    url = find_url(query)
    if url and "spotify.com" in url.lower():
        sq = await asyncio.to_thread(spotify_to_query, url)
        if sq:
            query = sq
        else:
            query = url
    elif url and ("youtube.com" in url or "youtu.be" in url or "instagram.com" in url or "tiktok.com" in url):
        base = f"lk_{uid}_{msg.message_id}"
        processing_msg = await msg.reply_text(box("🔗", "⏳ در حال دانلود لینک..."), parse_mode="HTML", **qp(msg))
        try:
            vpath = await asyncio.to_thread(download_video_file, url, base)
            if vpath and os.path.exists(vpath) and os.path.getsize(vpath) <= MAX_BYTES:
                with open(vpath, "rb") as f:
                    await context.bot.send_video(cid, video=f, supports_streaming=True, caption=f"🎬 {html.escape(query[:100])}", parse_mode="HTML", has_spoiler=True, **qp(msg))
            apath = await asyncio.to_thread(download_audio_link, url, base + "_a")
            if apath and os.path.exists(apath) and os.path.getsize(apath) <= MAX_BYTES:
                with open(apath, "rb") as f:
                    await context.bot.send_audio(cid, audio=f, title=query[:60], caption=f"🎧 {html.escape(query[:100])}", parse_mode="HTML", **qp(msg))
            await safe_delete(processing_msg)
        except Exception as e:
            logger.exception(e)
        finally:
            cleanup_base(base); cleanup_base(base+"_a")
        return
    elif url:
        base = f"du_{new_token()}"
        pm = await msg.reply_text(box("🔵", html.escape(T[lang]["searching"])), parse_mode="HTML", **qp(msg))
        try:
            apath = await asyncio.to_thread(download_audio_link, url, base)
            await safe_delete(pm)
            if apath and os.path.exists(apath) and os.path.getsize(apath) <= MAX_BYTES:
                with open(apath, "rb") as f:
                    await context.bot.send_audio(cid, audio=f, title=query[:60], caption=f"🎧 {html.escape(query[:100])}", parse_mode="HTML", **qp(msg))
                log_history(uid, query[:60], "")
            else:
                await msg.reply_text(box("🔵", html.escape(T[lang]["dl_fail"])), parse_mode="HTML", **qp(msg))
        finally:
            cleanup_base(base)
        return
    processing_msg = await msg.reply_text(box("🔵", html.escape(T[lang]["searching"] + f"\n{query[:60]}")), parse_mode="HTML", **qp(msg))
    try:
        tracks = await search_tracks(query, limit=6)
        title, artist = tracks[0] if tracks else (query, "")
        log_history(uid, title, artist)
        key = new_token()
        register(key, {"title": title, "artist": artist, "cover": "", "url": ""})
        await safe_delete(processing_msg)
        ok = await send_mp3_auto(cid, f"{title} {artist}".strip(), context, msg, title=title, performer=artist or None, markup=song_markup(key, {"title": title, "artist": artist or "—"}), cover_url="")
        if not ok:
            await msg.reply_text(box("🔵", html.escape(T[lang]["dl_fail"])), parse_mode="HTML", **qp(msg))
    except Exception as e:
        logger.exception(e)
        try:
            await safe_delete(processing_msg)
        except Exception:
            pass

async def on_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if not msg or not update.effective_user:
        return
    uid = update.effective_user.id
    add_user(update.effective_user)
    if is_banned(uid):
        return
    if uid in broadcast_wait and uid in ADMIN_IDS and is_group_chat(update) is False:
        broadcast_wait.discard(uid)
        users = get_all_users()
        await msg.reply_text(f"📣 شروع ارسال به {len(users)} کاربر...")
        ok = fail = 0
        for t in users:
            try:
                await msg.copy(t)
                ok += 1
            except Exception:
                fail += 1
            await asyncio.sleep(0.05)
        await msg.reply_text(f"✅ تمام شد.\nموفق: {ok}\nناموفق: {fail}")
        return
    if msg.voice or msg.video or msg.video_note:
        await do_recognize_flow(update, context)
    elif msg.audio or msg.document:
        if msg.document and not (msg.document.mime_type or "").startswith(("audio/","video/")):
            return
        if msg.video or (msg.document and (msg.document.mime_type or "").startswith("video/")):
            await do_recognize_flow(update, context)
        else:
            if is_group_chat(update) and not should_respond_in_group(update, context):
                return
            if not await check_join(update, context):
                return
            await do_effect_input(update, context)

async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if not msg or not msg.text or not update.effective_user:
        return
    txt_raw = msg.text.strip()
    u = update.effective_user
    uid = u.id
    add_user(u)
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
        await msg.reply_text(f"📣 شروع ارسال به {len(users)} کاربر...")
        s = 0
        for t in users:
            try:
                await context.bot.send_message(t, txt_raw)
                s += 1
                await asyncio.sleep(0.05)
            except Exception:
                continue
        await msg.reply_text(f"✅ ارسال شد: {s}")
        return
    if uid in support_wait:
        support_wait.discard(uid)
        lang = get_lang(uid)
        await msg.reply_text(box("💬", html.escape(T[lang]["support_ok"])), parse_mode="HTML", reply_markup=get_start_keyboard())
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
                rate = max(1, min(5, int(txt_raw.strip()[0])))
            except Exception:
                rate = 0
        add_feedback(uid, ftype, txt_raw[:1000], rate)
        lang = get_lang(uid)
        await msg.reply_text(box("💡", html.escape(T[lang]["feedback_ok"])), parse_mode="HTML", reply_markup=get_start_keyboard())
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
        await cmd_start(update, context); return
    if txt.startswith("/admin"):
        await cmd_admin(update, context); return
    if txt.startswith("/help"):
        await cmd_help(update, context); return
    if txt.startswith("/profile"):
        await cmd_profile(update, context); return
    if txt.startswith(("/mysongs","/history","/songs")):
        await cmd_mysongs(update, context); return
    if txt.startswith("/favs"):
        await send_favs(uid, update.effective_chat.id, context); return
    if txt.startswith("/effects"):
        await cmd_effects(update, context); return
    if txt.startswith(("/stats","/today","/ban","/unban","/banlist")):
        await on_admin_cmd(update, context); return
    if txt in ["📖 راهنما", "📖 Help", "📖 راهنما".strip()]:
        await cmd_help(update, context); return
    if txt in ["🎧 تشخیص آهنگ", "🎧 Detect"]:
        await msg.reply_text(box("🎧", html.escape(T[lang]["detect_hint"])), parse_mode="HTML", **qp(msg)); return
    if txt in ["🔎 جست‌وجوی آهنگ", "🔎 Search"]:
        await msg.reply_text(box("🔎", html.escape(T[lang]["search_hint"])), parse_mode="HTML", **qp(msg)); return
    if txt in ["📜 تاریخچه", "📜 History"]:
        await send_history(uid, update.effective_chat.id, context); return
    if txt in ["🌐 زبان / Language", "🌐 Language"]:
        await msg.reply_text(box("🌐", "Language / زبان 👇"), parse_mode="HTML", reply_markup=get_lang_keyboard(), **qp(msg)); return
    if txt in ["💬 پشتیبانی", "💬 Support"]:
        support_wait.add(uid)
        await msg.reply_text(box("💬", html.escape(T[lang]["support_ask"])), parse_mode="HTML", **qp(msg)); return
    if txt in ["💡 نظر / پیشنهاد", "💡 Feedback"]:
        await msg.reply_text(box("💡", html.escape(T[lang]["feedback_ask"])), parse_mode="HTML", reply_markup=get_feedback_keyboard(), **qp(msg)); return
    if txt in ["👤 پروفایل من", "🎶 آهنگ‌های من", "❤️ علاقه‌مندی‌ها"]:
        if "پروفایل" in txt:
            await send_profile(uid, update.effective_chat.id, context)
        elif "علاقه" in txt:
            await send_favs(uid, update.effective_chat.id, context)
        else:
            await send_history(uid, update.effective_chat.id, context)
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
    uid = u.id
    cid = q.message.chat_id if q.message else uid
    data = q.data or ""
    if is_banned(uid):
        return
    try:
        if data == "cancel_action":
            support_wait.discard(uid); feedback_wait.pop(uid, None); broadcast_wait.discard(uid)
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
            await context.bot.send_message(cid, box("🎧 خوش آمدید!", T[get_lang(uid)]["welcome"].format(name=html.escape(u.first_name or ""), bot=html.escape(BOT_NAME))), parse_mode="HTML", reply_markup=get_start_keyboard())
            return
        if data in ("lang_fa","lang_en"):
            nl = "fa" if data=="lang_fa" else "en"
            set_lang(uid, nl)
            await q.message.edit_text(box("🌐", html.escape(T[nl]["lang_ok"])), parse_mode="HTML")
            await context.bot.send_message(cid, "👇", reply_markup=get_main_menu(nl))
            return
        if data in ("fb_suggest","fb_critic","fb_rate"):
            ftype = {"fb_suggest":"suggest","fb_critic":"critic","fb_rate":"rate"}[data]
            feedback_wait[uid] = ftype
            lang = get_lang(uid)
            await context.bot.send_message(cid, box("💡", html.escape(T[lang]["feedback_ask"])), parse_mode="HTML")
            return
        if data == "show_help":
            await safe_delete(q.message)
            await clear_nav(uid, cid, context)
            m = await context.bot.send_message(cid, box("📖", T[get_lang(uid)]["help"]), parse_mode="HTML", reply_markup=get_start_keyboard())
            await nav_push(uid, m.message_id)
            return
        if data == "show_profile":
            if is_banned(uid):
                await q.answer("⛔ بن شده‌اید.", show_alert=True); return
            add_user(u)
            await send_profile(uid, cid, context, from_cb=True, message=q.message)
            return
        if data == "show_history":
            await safe_delete(q.message)
            await send_history(uid, cid, context)
            return
        if data == "show_favs":
            await safe_delete(q.message)
            await send_favs(uid, cid, context)
            return
        if data == "show_effects" or data == "back_effects":
            if is_banned(uid):
                return
            if uid not in user_files:
                rows = get_history(uid, 1)
                if rows and rows[0][1]:
                    hid, fid, track, perf, fn, th, dur, eff = rows[0]
                    user_files[uid] = {"file_id": fid, "title": track, "performer": perf, "file_name": fn or "music.mp3", "thumb_id": th or None, "duration": dur or 0}
                else:
                    await q.answer("اول یک موزیک بفرست 🎧", show_alert=True); return
            await safe_delete(q.message)
            await clear_nav(uid, cid, context)
            m = await context.bot.send_message(cid, "🎛 یک افکت انتخاب کن:", reply_markup=get_buttons())
            await nav_push(uid, m.message_id)
            return
        if data == "new_song":
            await safe_delete(q.message)
            await clear_nav(uid, cid, context)
            m = await context.bot.send_message(cid, "🎧 یک فایل موزیک جدید بفرست.")
            await nav_push(uid, m.message_id)
            return
        if data.startswith("fav_"):
            try:
                hid = int(data.split("_")[1])
            except Exception:
                return
            added = toggle_fav(uid, hid)
            await q.answer("❤️ به علاقه‌مندی‌ها اضافه شد." if added else "🤍 از علاقه‌مندی‌ها حذف شد.")
            try:
                rows = get_history(uid, 10)
                if rows:
                    await q.message.edit_reply_markup(reply_markup=build_history_keyboard(rows, uid))
            except Exception:
                pass
            return
        if data.startswith("hist_"):
            try:
                hid = int(data.split("_")[1])
            except Exception:
                return
            with db_lock:
                row = con.execute("SELECT file_id, track, performer, file_name, thumb_id, duration, title, artist FROM history WHERE id=? AND user_id=?", (hid, uid)).fetchone()
            if not row:
                await q.answer("Not found", show_alert=True); return
            fid, track, perf, fn, th, dur, title, artist = row
            if fid:
                user_files[uid] = {"file_id": fid, "title": track, "performer": perf, "file_name": fn or "music.mp3", "thumb_id": th or None, "duration": dur or 0}
                await safe_delete(q.message)
                await clear_nav(uid, cid, context)
                m = await context.bot.send_message(cid, box("🎵", f"<b>{html.escape(str(track))}</b>\n👤 {html.escape(str(perf))}\n\nحالا افکت انتخاب کن:"), reply_markup=get_buttons(), parse_mode="HTML")
                await nav_push(uid, m.message_id)
            else:
                t = title or track; a = artist or perf
                await context.bot.send_chat_action(cid, "upload_document")
                await send_mp3_auto(cid, f"{t} {a}".strip(), context, q.message, title=t, performer=a or None)
            return
        if data.startswith("prev_"):
            effect = data.replace("prev_","",1)
            if effect not in FILTERS:
                return
            if uid in processing:
                await q.answer("⏳ صبر کن پردازش قبلی تموم بشه.", show_alert=True); return
            if uid not in user_files:
                await q.answer("فایل پیدا نشد! دوباره موزیک بفرست.", show_alert=True); return
            await safe_delete(q.message)
            await clear_nav(uid, cid, context)
            m = await context.bot.send_message(cid, f"{EFFECT_EMOJI.get(effect,'🎧')} افکت <b>{EFFECT_FA.get(effect, effect)}</b>\n\nکیفیت خروجی را انتخاب کن:", reply_markup=get_quality_keyboard(effect), parse_mode="HTML")
            await nav_push(uid, m.message_id)
            return
        if data.startswith("go_"):
            parts = data.split("_")
            bitrate = parts[-1]
            effect = "_".join(parts[1:-1])
            if effect not in FILTERS or bitrate not in ("128","192","320"):
                return
            if uid in processing:
                await q.answer("⏳ یه پردازش در حال انجامه.", show_alert=True); return
            ok, tc = check_limit(uid)
            if not ok:
                await q.answer(f"⚠️ سقف روزانه‌ات تموم شد ({DAILY_LIMIT} تا در روز). فردا دوباره بیا.", show_alert=True); return
            if uid not in user_files:
                await q.answer("فایل پیدا نشد! دوباره بفرست.", show_alert=True); return
            info = user_files[uid]
            await safe_delete(q.message)
            await clear_nav(uid, cid, context)
            status = await context.bot.send_message(cid, f"{EFFECT_EMOJI.get(effect,'🎧')} در حال شروع پردازش...", parse_mode="HTML")
            await process_effect(context, cid, uid, status, info, effect, bitrate)
            return
        if data == "admin_stats":
            if uid not in ADMIN_IDS: return
            total, starts, proc = get_stats()
            await q.message.edit_text(box("📊 آمار کلی", f"👥 کاربران: {total}\n🚀 استارت‌ها: {starts}\n🎧 پردازش‌ها: {proc}"), parse_mode="HTML", reply_markup=get_admin_panel())
            return
        if data == "admin_daily":
            if uid not in ADMIN_IDS: return
            await q.message.edit_text(format_daily_text(), parse_mode="HTML", reply_markup=get_admin_panel())
            return
        if data == "admin_effects":
            if uid not in ADMIN_IDS: return
            rows = get_effect_stats()
            txt = "\n".join([f"{EFFECT_EMOJI.get(e,'🎧')} {EFFECT_FA.get(e,e)}: {c}" for e, c in rows]) if rows else "هنوز افکتی استفاده نشده."
            await q.message.edit_text(box("🎯 تحلیل افکت‌ها", txt), parse_mode="HTML", reply_markup=get_admin_panel())
            return
        if data == "admin_bans":
            if uid not in ADMIN_IDS: return
            rows = get_bans()
            txt = "\n".join([f"⛔ <code>{u2}</code> — {html.escape(r or '—')}" for u2, r in rows]) if rows else "لیست بن خالیه."
            await q.message.edit_text(box("⛔ لیست بن", txt + "\n\nبرای آنبن: /unban آیدی"), parse_mode="HTML", reply_markup=get_admin_panel())
            return
        if data.startswith("admin_users:"):
            if uid not in ADMIN_IDS: return
            page = int(data.split(":")[1])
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
            if uid not in ADMIN_IDS: return
            await q.message.edit_text(box("👑 پنل مدیریت", "پنل ادمین 👇"), parse_mode="HTML", reply_markup=get_admin_panel())
            return
        if data == "admin_broadcast":
            if uid not in ADMIN_IDS: return
            broadcast_wait.add(uid)
            await q.message.edit_text(box("📣", "متن بعدی یا فایل بعدی به همه ارسال می‌شود 👇"), parse_mode="HTML", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Cancel", callback_data="admin_back")]]))
            return
        if data == "cancel_broadcast":
            broadcast_wait.discard(uid)
            await q.message.edit_text(box("❌", "برادکست لغو شد."), parse_mode="HTML")
            return
        if data.startswith("ly:"):
            key = data.split(":",1)[1]
            info = pending.get(key)
            if not info:
                await q.answer("Expired", show_alert=True); return
            lyr = await asyncio.to_thread(fetch_lyrics, info["title"], info["artist"])
            if not lyr:
                await q.answer("No lyrics", show_alert=True); return
            text = lyr[:3500]
            chunks = [text[i:i+3500] for i in range(0, len(text), 3500)]
            for i, ch in enumerate(chunks):
                head = f"{info['title']} — {info['artist']}\n\n" if i==0 else ""
                await context.bot.send_message(cid, box("🔤 Lyrics", html.escape(head) + html.escape(ch)), parse_mode="HTML", **qp(q.message))
            return
        if data.startswith("ar:"):
            key = data.split(":",1)[1]
            info = pending.get(key)
            if not info:
                await q.answer("Expired", show_alert=True); return
            tracks = await search_tracks(info["artist"], limit=6)
            if not tracks:
                await q.answer("Not found", show_alert=True); return
            lines = [f"{i}. 🎵 <b>{html.escape(t)}</b>\n👤 {html.escape(a)}" for i,(t,a) in enumerate(tracks,1)]
            await context.bot.send_message(cid, box("🎤 Artist", "\n\n".join(lines)), parse_mode="HTML", **qp(q.message))
            return
        if data.startswith("wr:"):
            await q.answer("Send another part 🎧", show_alert=True)
            return
    except Exception as e:
        logger.exception(f"callback {data}: {e}")

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"OK")
    def log_message(self, *a):
        pass

def run_health():
    try:
        port = int(os.getenv("PORT","8000"))
        HTTPServer(("0.0.0.0", port), H).serve_forever()
    except Exception as e:
        logger.error(e)

def main():
    Thread(target=run_health, daemon=True).start()
    async def post_init(a):
        try:
            from telegram import BotCommand
            await a.bot.set_my_commands([BotCommand("start","🎧 شروع"), BotCommand("profile","👤 پروفایل من"), BotCommand("mysongs","🎶 آهنگ‌های من"), BotCommand("favs","❤️ علاقه‌مندی‌ها"), BotCommand("effects","🎛 افکت‌ها"), BotCommand("help","📖 راهنما"), BotCommand("admin","👑 ادمین")])
        except Exception:
            pass
    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("profile", cmd_profile))
    app.add_handler(CommandHandler(["mysongs","history","songs"], cmd_mysongs))
    app.add_handler(CommandHandler("effects", cmd_effects))
    app.add_handler(CommandHandler("admin", cmd_admin))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("today", cmd_today))
    app.add_handler(CommandHandler(["ban","unban","banlist"], on_admin_cmd))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO | filters.VIDEO | filters.VIDEO_NOTE | filters.Document.ALL, on_media))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    print("Bot started...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
