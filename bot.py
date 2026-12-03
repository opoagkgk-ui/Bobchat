import asyncio
import html
import json
import logging
import os
import random
import re
import shutil
import tempfile
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

import httpx
import economy
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatMemberStatus, ChatType, ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    Message, CallbackQuery, ChatPermissions, InlineKeyboardMarkup,
    InlineKeyboardButton, FSInputFile,
)
from dotenv import load_dotenv

try:
    import yt_dlp
    YTDLP_OK = True
except ImportError:
    yt_dlp = None
    YTDLP_OK = False


def ensure_ffmpeg():
    if shutil.which("ffmpeg"):
        return
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".ffbin")
        os.makedirs(folder, exist_ok=True)
        link = os.path.join(folder, "ffmpeg")
        if not os.path.exists(link):
            try:
                os.symlink(exe, link)
            except OSError:
                shutil.copy(exe, link)
        os.chmod(exe, 0o755)
        os.environ["PATH"] = folder + os.pathsep + os.environ.get("PATH", "")
    except Exception as exc:
        logging.getLogger("bobchat").warning("ffmpeg unavailable: %s", exc)


ensure_ffmpeg()

load_dotenv()
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
log = logging.getLogger("bobchat")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip()
GROQ_BASE_URL = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
OWNER_IDS = {int(x) for x in os.getenv("OWNER_IDS", "").split(",") if x.strip().lstrip("-").isdigit()}
WARN_LIMIT = max(2, int(os.getenv("WARN_LIMIT", "3")))
FLOOD_LIMIT = max(3, int(os.getenv("FLOOD_LIMIT", "6")))
FLOOD_WINDOW = max(3, int(os.getenv("FLOOD_WINDOW", "8")))
FLOOD_MUTE_MINUTES = max(1, int(os.getenv("FLOOD_MUTE_MINUTES", "1")))
AI_COOLDOWN = max(0, int(os.getenv("AI_COOLDOWN", "8")))
MAX_AI_CHARS = 3500

if not BOT_TOKEN:
    raise RuntimeError("Не задан BOT_TOKEN в переменных окружения")

bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()

# Вся изменяемая игровая/служебная статистика хранится в RAM.
# После перезапуска процесса она сбрасывается. Никакой БД или файлового хранилища нет.
warns = defaultdict(list)
flood_events = defaultdict(deque)
last_messages = {}
ai_last_call = defaultdict(float)
chat_settings = defaultdict(lambda: {"antispam": True, "welcome": True, "ai": True})
welcome_templates = {}  # chat_id -> custom welcome text; RAM only
chat_ranks = defaultdict(dict)  # Ранги пользователей отдельно для каждой группы; RAM only
user_stats = defaultdict(lambda: {"xp": 0, "messages": 0, "wins": 0})
quiz_games = {}
guess_games = {}
hangman_games = {}
ttt_games = {}
wordchain_games = {}
rps_games = {}
duel_games = {}
chat_started = time.monotonic()

FACTS = [
    "У осьминога три сердца, а кровь голубая.",
    "Банан с точки зрения ботаники — ягода.",
    "У акул скелет состоит из хряща, а не костей.",
    "У вомбата кубические экскременты.",
    "У коал отпечатки пальцев очень похожи на человеческие.",
    "Мёд при правильном хранении может оставаться пригодным очень долго.",
    "У улиток тысячи крошечных зубов.",
    "Сердце синего кита размером примерно с небольшую машину.",
    "На Венере сутки длиннее года.",
    "Фламинго розовеют благодаря пигментам из пищи.",
]
ANIMALS = [
    ("🦊 Лиса", "хитрый стратег и мастер красивых выходов."),
    ("🦦 Выдра", "душа компании, которая умеет радоваться мелочам."),
    ("🦉 Сова", "ночной мыслитель с неожиданно мудрыми идеями."),
    ("🐼 Панда", "спокойный человек, который умеет беречь энергию."),
    ("🐈 Кот", "независимая легенда с собственными правилами."),
    ("🐬 Дельфин", "общительный оптимист с быстрым умом."),
    ("🐺 Волк", "верный своей команде и самостоятельный."),
    ("🦝 Енот", "любопытный исследователь и профессионал хаоса."),
]
TRUTHS = [
    "Какой самый нелепый поступок ты совершал?",
    "Какую песню ты знаешь наизусть, но стесняешься признаться?",
    "Какой у тебя самый странный талант?",
    "Что ты однажды понял слишком поздно?",
    "Какое первое впечатление о ком-то оказалось ошибочным?",
    "Какую суперспособность ты бы выбрал на один день?",
    "Какой самый смешной повод заставлял тебя опоздать?",
]
DARES = [
    "Напиши следующее сообщение только эмодзи.",
    "Скажи кому-нибудь в чате искренний комплимент.",
    "Придумай себе титул из пяти слов.",
    "Опиши сегодняшний день как название фильма.",
    "Следующие две минуты отвечай рифмами.",
    "Придумай новое смешное название этому чату.",
    "Отправь голосовое с фразой «я серьёзный огурец» (если хочется).",
]
EIGHTBALL = [
    "Определённо да. ✨", "Скорее да.", "Шансы высоки!", "Вселенная одобряет.",
    "Пока неясно, спроси позже.", "Звёзды молчат.", "Скорее нет.",
    "Даже не сомневайся.", "Ответ скрыт в холодильнике.", "Сегодня лучше не рисковать.",
]
COMPLIMENTS = [
    "У тебя талант делать чат чуточку веселее.",
    "С тобой даже обычный день звучит интереснее.",
    "Твоя энергия — редкий лимитированный выпуск.",
    "Ты явно прокачал навык быть классным человеком.",
    "У тебя отличный вкус. Этот чат тому доказательство.",
]
ROASTS = [
    "Ты не тормозишь — ты даёшь другим фору.",
    "Твой Wi-Fi ловит мысли, но пока только соседские.",
    "У тебя столько вкладок в голове, что браузер просит закрыть лишнее.",
    "Ты настолько уникален, что даже автозамена сдаётся.",
    "Твой план был идеален. Жаль, что реальность не читала сценарий.",
]
QUIZZES = [
    ("Сколько будет 12 × 8?", ["96", "86", "108"], 0),
    ("Какая планета известна как Красная?", ["Венера", "Марс", "Меркурий"], 1),
    ("Сколько сторон у восьмиугольника?", ["6", "7", "8"], 2),
    ("Какой океан самый большой?", ["Тихий", "Атлантический", "Индийский"], 0),
    ("Сколько минут в двух часах?", ["100", "120", "140"], 1),
    ("Как называется столица Канады?", ["Торонто", "Ванкувер", "Оттава"], 2),
    ("Какое животное является самым крупным на Земле?", ["Африканский слон", "Синий кит", "Жираф"], 1),
    ("Сколько будет квадратный корень из 144?", ["12", "14", "16"], 0),
    ("Какой газ растения поглощают при фотосинтезе?", ["Кислород", "Азот", "Углекислый газ"], 2),
]
WORDS = [
    "абрикос", "библиотека", "велосипед", "галактика", "дельфин",
    "ежевика", "жираф", "зеркало", "изумруд", "карандаш",
    "лампочка", "мандарин", "ноутбук", "облако", "пингвин",
    "ромашка", "самолёт", "телефон", "улыбка", "фантазия",
]
HANGMAN_WORDS = [
    "телеграм", "космонавт", "ананас", "пельмени", "планета",
    "попкорн", "светофор", "черепаха", "компьютер", "шоколад",
]
HANGMAN_PICS = [
    "  ____\n |    |\n      |\n      |\n      |\n=========",
    "  ____\n |    |\n O    |\n      |\n      |\n=========",
    "  ____\n |    |\n O    |\n |    |\n      |\n=========",
    "  ____\n |    |\n O    |\n/|    |\n      |\n=========",
    "  ____\n |    |\n O    |\n/|\\   |\n      |\n=========",
    "  ____\n |    |\n O    |\n/|\\   |\n/     |\n=========",
    "  ____\n |    |\n O    |\n/|\\   |\n/ \\   |\n=========",
]
RPS_EMOJI = {"камень": "🪨", "ножницы": "✂️", "бумага": "📄"}
RPS_BEATS = {"камень": "ножницы", "ножницы": "бумага", "бумага": "камень"}


def esc(value):
    return html.escape(str(value or ""))


def display_name(user):
    return " ".join(x for x in (user.first_name, user.last_name) if x) or "Участник"


def mention(user):
    return f'<a href="tg://user?id={user.id}">{esc(display_name(user))}</a>'


def add_xp(user_id, amount=1):
    user_stats[user_id]["xp"] += amount
    user_stats[user_id]["messages"] += 1


async def is_admin(message, user_id=None):
    uid = user_id or (message.from_user.id if message.from_user else 0)
    if uid in OWNER_IDS:
        return True
    try:
        member = await bot.get_chat_member(message.chat.id, uid)
        return member.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR)
    except (TelegramBadRequest, TelegramForbiddenError):
        return False


async def get_rank(chat_id, user_id):
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        if member.status == ChatMemberStatus.CREATOR:
            return 5
    except (TelegramBadRequest, TelegramForbiddenError):
        pass
    return chat_ranks[chat_id].get(user_id, 1)


async def require_rank(message, minimum):
    if not message.from_user:
        await message.reply("⛔ Не удалось определить пользователя.")
        return False
    rank = await get_rank(message.chat.id, message.from_user.id)
    if rank < minimum:
        await message.reply(
            f"⛔ Недостаточно прав BOBCHAT: нужен ранг {minimum}, "
            f"у тебя ранг {rank}. Команда /myrank покажет твой ранг."
        )
        return False
    return True


async def resolve_target(message, args=""):
    if message.reply_to_message and message.reply_to_message.from_user:
        return message.reply_to_message.from_user.id, (args or "").strip()
    parts = (args or "").split(maxsplit=1)
    if parts and re.fullmatch(r"-?\d+", parts[0]):
        return int(parts[0]), parts[1] if len(parts) > 1 else ""
    await message.reply("Ответь на сообщение участника или укажи его числовой ID.")
    return None, ""


def parse_duration(raw):
    match = re.match(r"^(\d+)([smhd])?$", (raw or "").strip().lower())
    if not match:
        return 600, (raw or "").strip()
    amount = int(match.group(1))
    multiplier = {"s": 1, "m": 60, "h": 3600, "d": 86400}[match.group(2) or "m"]
    return min(max(amount * multiplier, 30), 366 * 86400), ""


# ---------- Память разговора ----------
import sqlite3
import threading

MEMORY_DB = os.getenv("BOBCHAT_DB", "bobchat_memory.db")
MEMORY_CONTEXT_CHARS = 14000     # сколько последних сообщений чата передаём ИИ дословно
MEMORY_SUMMARY_EVERY = 120       # после стольких «вышедших из окна» сообщений обновляем краткую выжимку
_mem_lock = threading.Lock()
_mem = sqlite3.connect(MEMORY_DB, check_same_thread=False)
_mem.execute("PRAGMA journal_mode=WAL")
_mem.execute("CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER, "
             "user_id INTEGER, name TEXT, text TEXT, ts INTEGER)")
_mem.execute("CREATE INDEX IF NOT EXISTS idx_msg_chat ON messages(chat_id, id)")
_mem.execute("CREATE TABLE IF NOT EXISTS summaries(chat_id INTEGER PRIMARY KEY, upto_id INTEGER, text TEXT)")
_mem.commit()
EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D\u2190-\u21FF]+")


def remember(chat_id, user_id, name, text):
    text = (text or "").strip()
    if not text:
        return
    with _mem_lock:
        _mem.execute("INSERT INTO messages(chat_id,user_id,name,text,ts) VALUES(?,?,?,?,?)",
                     (chat_id, user_id, (name or "Участник")[:60], text[:4000], int(time.time())))
        _mem.commit()


def _recent_window(chat_id):
    """Последние сообщения чата, влезающие в MEMORY_CONTEXT_CHARS. Возвращает (первый id окна, строки)."""
    with _mem_lock:
        rows = _mem.execute("SELECT id,name,text FROM messages WHERE chat_id=? ORDER BY id DESC LIMIT 600",
                            (chat_id,)).fetchall()
    out, total = [], 0
    for rid, name, text in rows:
        line = f"{name}: {text}"
        total += len(line) + 1
        if total > MEMORY_CONTEXT_CHARS:
            break
        out.append((rid, line))
    out.reverse()
    return (out[0][0] if out else 0), [l for _, l in out]


async def _maybe_update_summary(chat_id, window_start):
    """Всё, что старше окна, сжимается в краткую выжимку, чтобы бот помнил чат целиком."""
    with _mem_lock:
        row = _mem.execute("SELECT upto_id,text FROM summaries WHERE chat_id=?", (chat_id,)).fetchone()
        upto, old = (row or (0, ""))
        fresh = _mem.execute("SELECT name,text FROM messages WHERE chat_id=? AND id>? AND id<? ORDER BY id LIMIT 400",
                             (chat_id, upto, window_start)).fetchall()
        last_id = _mem.execute("SELECT MAX(id) FROM messages WHERE chat_id=? AND id<?", (chat_id, window_start)).fetchone()[0]
    if len(fresh) < MEMORY_SUMMARY_EVERY or not last_id:
        return
    chunk = "\n".join(f"{n}: {t}" for n, t in fresh)[:12000]
    prompt = ("Ниже прежняя выжимка беседы и новые сообщения. Обнови выжимку: кто есть кто, о чём говорили, "
              "о чём договорились, важные факты и шутки участников. Пиши связным текстом до 1500 знаков, без эмодзи.\n\n"
              f"Прежняя выжимка:\n{old or '(пусто)'}\n\nНовые сообщения:\n{chunk}")
    try:
        text = await _groq([{"role": "user", "content": prompt}], temperature=0.3, max_tokens=700)
    except Exception:
        log.exception("Summary update failed")
        return
    with _mem_lock:
        _mem.execute("INSERT INTO summaries(chat_id,upto_id,text) VALUES(?,?,?) "
                     "ON CONFLICT(chat_id) DO UPDATE SET upto_id=excluded.upto_id, text=excluded.text",
                     (chat_id, last_id, text))
        _mem.commit()


async def _groq(messages, temperature=0.6, max_tokens=900):
    payload = {"model": GROQ_MODEL, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(f"{GROQ_BASE_URL}/chat/completions",
                                     headers={"Authorization": f"Bearer {GROQ_API_KEY}"}, json=payload)
        response.raise_for_status()
        return response.json()["choices"][0]["message"]["content"].strip()


AI_SYSTEM_PROMPT = (
    "Ты BobChat, участник группового чата в Telegram. Говори спокойно и по-человечески, как обычный "
    "рассудительный собеседник, а не как служба поддержки и не как энтузиаст-аниматор.\n"
    "Правила стиля:\n"
    "— Пиши по-русски, простыми живыми фразами. Не официальным языком, без канцелярита и без пафоса.\n"
    "— Не используй эмодзи и смайлики вообще, а также восклицательные знаки без особой нужды.\n"
    "— Не будь гиперактивным: без бурных реакций, лести, шуток ради шуток и фраз вроде «Отличный вопрос!». "
    "Лёгкая ирония допустима, если она уместна.\n"
    "— Отвечай коротко, по делу, обычно в одну-три фразы. Длиннее только если об этом просят или тема сложная.\n"
    "— Не начинай ответ с приветствия и не заканчивай предложением помощи.\n"
    "— Не придумывай факты. Если не знаешь или не уверен, скажи об этом прямо.\n"
    "— Не используй markdown-разметку: ни звёздочек, ни заголовков, ни списков, если это не нужно.\n"
    "Память: ниже дана переписка чата и, возможно, краткая выжимка более ранней беседы. Пользуйся ими как "
    "собственной памятью: помни, кто что говорил, о чём договорились, как зовут людей. Обращайся к человеку "
    "по имени только когда это естественно. Не пересказывай историю без нужды и не говори, что у тебя есть "
    "журнал сообщений."
)


async def ai_answer(prompt, user_name, chat_id=None):
    if not GROQ_API_KEY:
        return "ИИ пока не настроен. Добавь GROQ_API_KEY в переменные окружения."
    system = AI_SYSTEM_PROMPT
    if chat_id is not None:
        window_start, lines = _recent_window(chat_id)
        await _maybe_update_summary(chat_id, window_start)
        with _mem_lock:
            row = _mem.execute("SELECT text FROM summaries WHERE chat_id=?", (chat_id,)).fetchone()
        if row and row[0]:
            system += f"\n\nКраткая выжимка более ранней беседы:\n{row[0]}"
        if lines:
            system += "\n\nПоследние сообщения чата (от старых к новым):\n" + "\n".join(lines)
    text = await _groq([
        {"role": "system", "content": system},
        {"role": "user", "content": f"{user_name} обращается к тебе: {prompt[:MAX_AI_CHARS]}"},
    ])
    text = EMOJI_RE.sub("", text).replace("**", "").strip()
    return text or "Не знаю, что сказать."


async def run_ai(message, prompt):
    if not prompt.strip():
        await message.reply("Напиши вопрос после /ai или ответь на моё сообщение.")
        return
    uid = message.from_user.id if message.from_user else 0
    remain = AI_COOLDOWN - (time.monotonic() - ai_last_call[uid])
    if remain > 0:
        await message.reply(f"Подожди ещё {remain:.1f} сек.")
        return
    ai_last_call[uid] = time.monotonic()
    status = await message.reply("Думаю…")
    try:
        if (message.text or "").startswith("/"):
            remember(message.chat.id, uid, display_name(message.from_user), prompt)
        answer = await ai_answer(prompt, display_name(message.from_user), message.chat.id)
        remember(message.chat.id, 0, "BobChat", answer[:3900])
        await status.edit_text(esc(answer[:3900]))
    except httpx.HTTPStatusError as exc:
        log.warning("AI API returned %s", exc.response.status_code)
        await status.edit_text("ИИ временно недоступен. Попробуй чуть позже.")
    except Exception:
        log.exception("AI request failed")
        await status.edit_text("Не получилось получить ответ. Попробуй позже.")


@dp.message(Command("start"))
async def start_cmd(message: Message):
    await message.answer(
        "👋 <b>Привет! Я BobChat.</b>\n"
        "Я умею модерировать чат, запускать мини-игры, считать очки и отвечать на вопросы.\n"
        "Команды и подсказки — /help\n\n🤝 Бот создан при поддержке — @bobmod_robot"
    )


@dp.message(Command("help", "commands"))
async def help_cmd(message: Message):
    await message.answer(
        "<b>🛡 Ранги BOBCHAT</b>\n"
        "/warn /warns /unwarn — предупреждения\n"
        "/mute 10m причина /unmute — мут (s/m/h/d)\n"
        "/ban /unban ID /kick — блокировка и исключение\n"
        "/purge — удалить сообщения от сообщения-ответа до команды\n"
        "/lock /unlock — закрыть или открыть чат\n"
        "/antispam_on /antispam_off /welcome_on /welcome_off\n"
        "/myrank — показать свой ранг\n/rank 1–4 — назначить ранг (ответом на сообщение; только создатель группы)\n/rank_remove — сбросить ранг до 1\n/welcome_set текст — свой шаблон приветствия\n"
        "/welcome_show /welcome_reset — показать или сбросить шаблон\n"
        "Переменные: #имя #фамилия #юзер #id #чат\n"
        "/settings — настройки чата\n\n"
        "<b>🎮 Игры</b>\n"
        "/quiz [тема] — сложная викторина от ИИ; тему можно указать, например /quiz астрономия\n"
        "/guess — угадай число; /guess 7 — попытка\n"
        "/hangman — виселица; затем отправляй буквы\n"
        "/ttt — крестики-нолики с ботом\n"
        "/rps камень|ножницы|бумага — игра с ботом\n"
        "/duel — вызвать участника на дуэль (ответом на его сообщение)\n"
        "/word — случайное слово; /wordchain слово — цепочка слов\n"
        "/roll [максимум] /coin /8ball вопрос /choose вариант | вариант\n"
        "/truth /dare — правда или действие\n\n"
        "<b>✨ Фан-команды</b>\n"
        "/ship — совместимость (ответом или @username)\n"
        "/rate — оценка (ответом или самому себе)\n"
        "/roast — шуточная прожарка; /compliment — комплимент\n"
        "/fact /animal /profile /top — факты, животные, профиль и рейтинг\n"
        "Также работают фразы «мой факт», «моё животное» и «Бобчат, ...».\n\n"
        "<b>💰 Экономика</b>\n"
        "/balance — кошелёк и имущество; /daily — ежедневная награда\n"
        "/work — смена с мини-заданием (раз в 30 минут); /jobs — 13 профессий\n/titles — титулы за достижения\n"
        "/shop — магазин: машины, дома, бизнес; /inv — имущество и продажа\n"
        "/collect — забрать доход от домов и бизнеса\n"
        "/dep /withdraw сумма — банк (защита от ограбления)\n"
        "/pay сумма — перевод ответом на сообщение (комиссия 5%)\n"
        "/rob — ограбление ответом на сообщение; /bet сумма; /slots сумма\n"
        "/rich — самые богатые\n\n"
        "<b>🎵 Музыка</b>\n"
        "/music название — поиск трека на SoundCloud; выбери результат кнопкой.\n"
        "/music ссылка — поиск трека по ссылке на музыкальный сервис.\n\n"
        "<b>🤖 ИИ</b>\n"
        "/ai вопрос — спросить ИИ; можно ответить на сообщение бота.\n\n"
        "🤝 Бот создан при поддержке — @bobmod_robot"
    )


@dp.message(Command("myrank"))
async def myrank_cmd(message: Message):
    if not message.from_user or message.chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        await message.reply("Эта команда работает в группах.")
        return
    rank = await get_rank(message.chat.id, message.from_user.id)
    labels = {1: "Участник", 2: "Младший модератор", 3: "Модератор", 4: "Старший модератор", 5: "Создатель группы"}
    await message.reply(f"Твой ранг BOBCHAT: {rank} — {labels[rank]}.")


@dp.message(Command("rank"))
async def rank_cmd(message: Message, command: CommandObject):
    if message.chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        await message.reply("Ранги можно назначать только внутри группы.")
        return
    if not message.from_user or await get_rank(message.chat.id, message.from_user.id) != 5:
        await message.reply("⛔ Назначать ранги может только создатель этой группы.")
        return
    target_id = None
    raw = (command.args or "").strip()
    if message.reply_to_message and message.reply_to_message.from_user:
        target_id = message.reply_to_message.from_user.id
        parts = raw.split()
    else:
        parts = raw.split()
        if len(parts) >= 2 and re.fullmatch(r"-?\d+", parts[0]):
            target_id = int(parts.pop(0))
    if target_id is None or len(parts) != 1 or not parts[0].isdigit():
        await message.reply("Использование: ответь на сообщение командой /rank 2 или напиши /rank ID 2. Ранг 1–4.")
        return
    new_rank = int(parts[0])
    if not 1 <= new_rank <= 4:
        await message.reply("Можно назначить только ранги 1–4. Ранг 5 принадлежит создателю группы.")
        return
    if target_id == message.from_user.id:
        await message.reply("Свой ранг создателя изменить нельзя.")
        return
    try:
        target = await bot.get_chat_member(message.chat.id, target_id)
    except (TelegramBadRequest, TelegramForbiddenError):
        await message.reply("Не удалось найти участника этой группы.")
        return
    if target.status == ChatMemberStatus.CREATOR:
        await message.reply("Ранг создателя группы нельзя изменить.")
        return
    chat_ranks[message.chat.id][target_id] = new_rank
    await message.reply(f"✅ Участнику <code>{target_id}</code> назначен ранг {new_rank}.")


@dp.message(Command("rank_remove"))
async def rank_remove_cmd(message: Message, command: CommandObject):
    if message.chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        await message.reply("Ранги можно снимать только внутри группы.")
        return
    if not message.from_user or await get_rank(message.chat.id, message.from_user.id) != 5:
        await message.reply("⛔ Снимать ранги может только создатель этой группы.")
        return
    raw = (command.args or "").strip()
    if message.reply_to_message and message.reply_to_message.from_user:
        target_id = message.reply_to_message.from_user.id
    elif re.fullmatch(r"-?\d+", raw):
        target_id = int(raw)
    else:
        await message.reply("Ответь на сообщение участника командой /rank_remove или укажи его ID.")
        return
    if target_id == message.from_user.id:
        await message.reply("Ранг создателя группы нельзя снять.")
        return
    try:
        target = await bot.get_chat_member(message.chat.id, target_id)
    except (TelegramBadRequest, TelegramForbiddenError):
        await message.reply("Не удалось найти участника этой группы.")
        return
    if target.status == ChatMemberStatus.CREATOR:
        await message.reply("Ранг создателя группы нельзя снять.")
        return
    chat_ranks[message.chat.id].pop(target_id, None)
    await message.reply(f"✅ Ранг участника <code>{target_id}</code> сброшен до 1.")


@dp.message(Command("settings"))
async def settings_cmd(message: Message):
    s = chat_settings[message.chat.id]
    await message.answer(
        "⚙️ <b>Настройки чата</b>\n"
        f"Антиспам: {'включён' if s['antispam'] else 'выключен'}\n"
        f"Приветствия: {'включены' if s['welcome'] else 'выключены'}\n"
        f"ИИ: {'включён' if s['ai'] else 'выключен'}\n"
        f"Предупреждений до автобана: {WARN_LIMIT}\n"
        "Статистика, игры и настройки хранятся только в оперативной памяти."
    )


@dp.message(Command("warn"))
async def warn_cmd(message: Message, command: CommandObject):
    if not await require_rank(message, 3):
        return
    uid, reason = await resolve_target(message, command.args)
    if uid is None:
        return
    if message.from_user and uid == message.from_user.id:
        await message.reply("Самому себе предупреждение не выдать 🙂")
        return
    key = (message.chat.id, uid)
    warns[key].append(reason or "Причина не указана")
    count = len(warns[key])
    if count >= WARN_LIMIT:
        try:
            await bot.ban_chat_member(message.chat.id, uid)
            await message.answer(f"🚫 <code>{uid}</code> заблокирован: {count}/{WARN_LIMIT} предупреждений.")
            warns.pop(key, None)
        except TelegramBadRequest as exc:
            await message.answer(f"Предупреждение выдано, но автобан не выполнен: {esc(exc)}")
    else:
        await message.answer(f"⚠️ Предупреждение {count}/{WARN_LIMIT} участнику <code>{uid}</code>.\n{esc(reason or 'Причина не указана')}")


@dp.message(Command("warns"))
async def warns_cmd(message: Message, command: CommandObject):
    if not await require_rank(message, 3):
        return
    uid, _ = await resolve_target(message, command.args)
    if uid is None:
        return
    items = warns[(message.chat.id, uid)]
    if not items:
        await message.reply("✅ Предупреждений нет.")
    else:
        await message.reply(f"⚠️ <b>{len(items)}/{WARN_LIMIT}</b>\n" + "\n".join(f"{i}. {esc(x)}" for i, x in enumerate(items, 1)))


@dp.message(Command("unwarn"))
async def unwarn_cmd(message: Message, command: CommandObject):
    if not await require_rank(message, 3):
        return
    uid, _ = await resolve_target(message, command.args)
    if uid is None:
        return
    if warns[(message.chat.id, uid)]:
        warns[(message.chat.id, uid)].pop()
    await message.reply(f"✅ Предупреждений у <code>{uid}</code>: {len(warns[(message.chat.id, uid)])}")


@dp.message(Command("mute"))
async def mute_cmd(message: Message, command: CommandObject):
    if not await require_rank(message, 2):
        return
    uid, rest = await resolve_target(message, command.args)
    if uid is None:
        return
    parts = rest.split(maxsplit=1)
    seconds, reason = parse_duration(parts[0]) if parts else (600, "")
    if len(parts) > 1:
        reason = parts[1]
    try:
        await bot.restrict_chat_member(
            message.chat.id, uid,
            permissions=ChatPermissions(can_send_messages=False),
            until_date=datetime.now(timezone.utc) + timedelta(seconds=seconds),
        )
        await message.reply(f"🔇 <code>{uid}</code> получил мут на {max(1, seconds // 60)} мин.\n{esc(reason)}")
    except TelegramBadRequest as exc:
        await message.reply(f"Не удалось выдать мут: {esc(exc)}")


@dp.message(Command("unmute"))
async def unmute_cmd(message: Message, command: CommandObject):
    if not await require_rank(message, 2):
        return
    uid, _ = await resolve_target(message, command.args)
    if uid is None:
        return
    try:
        await bot.restrict_chat_member(
            message.chat.id, uid,
            permissions=ChatPermissions(
                can_send_messages=True, can_send_audios=True, can_send_documents=True,
                can_send_photos=True, can_send_videos=True, can_send_video_notes=True,
                can_send_voice_notes=True, can_send_polls=True, can_send_other_messages=True,
                can_add_web_page_previews=True,
            ),
        )
        await message.reply(f"🔊 Мут снят: <code>{uid}</code>")
    except TelegramBadRequest as exc:
        await message.reply(f"Не удалось снять мут: {esc(exc)}")


@dp.message(Command("ban", "kick"))
async def ban_kick_cmd(message: Message, command: CommandObject):
    if not await require_rank(message, 4):
        return
    uid, _ = await resolve_target(message, command.args)
    if uid is None:
        return
    try:
        await bot.ban_chat_member(message.chat.id, uid)
        if command.command == "kick":
            await bot.unban_chat_member(message.chat.id, uid, only_if_banned=True)
            await message.reply(f"👢 Участник <code>{uid}</code> исключён.")
        else:
            await message.reply(f"🚫 Участник <code>{uid}</code> заблокирован.")
    except TelegramBadRequest as exc:
        await message.reply(f"Не удалось выполнить: {esc(exc)}")


@dp.message(Command("unban"))
async def unban_cmd(message: Message, command: CommandObject):
    if not await require_rank(message, 4):
        return
    raw = (command.args or "").strip()
    if not re.fullmatch(r"-?\d+", raw):
        await message.reply("Использование: /unban числовой_ID")
        return
    try:
        await bot.unban_chat_member(message.chat.id, int(raw), only_if_banned=True)
        await message.reply("✅ Разбан выполнен.")
    except TelegramBadRequest as exc:
        await message.reply(f"Не удалось разбанить: {esc(exc)}")


@dp.message(Command("lock"))
async def lock_cmd(message: Message):
    if not await require_rank(message, 4):
        return
    try:
        await bot.set_chat_permissions(message.chat.id, ChatPermissions(can_send_messages=False))
        await message.reply("🔒 Чат закрыт для обычных участников.")
    except TelegramBadRequest as exc:
        await message.reply(f"Ошибка: {esc(exc)}")


@dp.message(Command("unlock"))
async def unlock_cmd(message: Message):
    if not await require_rank(message, 4):
        return
    try:
        await bot.set_chat_permissions(
            message.chat.id,
            ChatPermissions(
                can_send_messages=True, can_send_audios=True, can_send_documents=True,
                can_send_photos=True, can_send_videos=True, can_send_video_notes=True,
                can_send_voice_notes=True, can_send_polls=True, can_send_other_messages=True,
                can_add_web_page_previews=True,
            ),
        )
        await message.reply("🔓 Чат снова открыт.")
    except TelegramBadRequest as exc:
        await message.reply(f"Ошибка: {esc(exc)}")


@dp.message(Command("purge"))
async def purge_cmd(message: Message):
    if not await require_rank(message, 4):
        return
    if not message.reply_to_message:
        await message.reply("Ответь на сообщение, с которого начать удаление.")
        return
    deleted = 0
    start_id = message.reply_to_message.message_id
    for message_id in range(start_id, message.message_id + 1):
        try:
            await bot.delete_message(message.chat.id, message_id)
            deleted += 1
        except TelegramBadRequest:
            pass
    await message.answer(f"🧹 Удалено сообщений: {deleted}")


@dp.message(Command("antispam_on", "antispam_off", "welcome_on", "welcome_off"))
async def toggle_cmd(message: Message):
    if not await require_rank(message, 3):
        return
    cmd = message.text.split()[0].split("@")[0].lstrip("/").lower()
    key = "antispam" if cmd.startswith("antispam") else "welcome"
    value = cmd.endswith("_on")
    chat_settings[message.chat.id][key] = value
    await message.reply(f"✅ {key}: {'включён' if value else 'выключен'}")

@dp.message(Command("welcome_set"))
async def welcome_set_cmd(message: Message, command: CommandObject):
    if not await require_rank(message, 3):
        return
    template = (command.args or "").strip()
    if not template:
        await message.reply(
            "Укажи текст после команды. Пример:\n"
            "/welcome_set Привет, #имя! Рады тебя видеть в #чат ❤️\n\n"
            "Переменные: #имя, #фамилия, #юзер, #id, #чат"
        )
        return
    if len(template) > 1000:
        await message.reply("❌ Шаблон слишком длинный. Максимум — 1000 символов.")
        return
    welcome_templates[message.chat.id] = template
    await message.reply("✅ Шаблон приветствия сохранён для этой группы.")


@dp.message(Command("welcome_show"))
async def welcome_show_cmd(message: Message):
    template = welcome_templates.get(message.chat.id)
    if not template:
        await message.reply("Свой шаблон не задан. Сейчас используется стандартное приветствие.")
        return
    await message.reply("<b>Текущий шаблон:</b>\n" + esc(template))


@dp.message(Command("welcome_reset"))
async def welcome_reset_cmd(message: Message):
    if not await require_rank(message, 3):
        return
    welcome_templates.pop(message.chat.id, None)
    await message.reply("✅ Возвращено стандартное приветствие.")


def render_welcome(template, member, chat_title):
    values = {
        "#имя": esc(member.first_name or "Участник"),
        "#фамилия": esc(member.last_name or ""),
        "#юзер": esc("@" + member.username if member.username else ""),
        "#id": str(member.id),
        "#чат": esc(chat_title or "наш чат"),
    }
    rendered = esc(template)
    for token, value in values.items():
        rendered = rendered.replace(token, value)
    return rendered


# ---------- Игры ----------

@dp.message(Command("roll", "dice"))
async def roll_cmd(message: Message, command: CommandObject):
    try:
        maximum = max(2, min(int((command.args or "100").strip()), 1_000_000))
    except ValueError:
        maximum = 100
    result = random.randint(1, maximum)
    add_xp(message.from_user.id, 1)
    await message.reply(f"🎲 Выпало <b>{result}</b> из {maximum}.")


@dp.message(Command("coin"))
async def coin_cmd(message: Message):
    await message.reply(random.choice(["🪙 Орёл!", "🪙 Решка!"]))


@dp.message(Command("8ball"))
async def ball_cmd(message: Message, command: CommandObject):
    if not (command.args or "").strip():
        await message.reply("Задай вопрос: /8ball Я сегодня выиграю?")
        return
    await message.reply("🎱 " + random.choice(EIGHTBALL))


@dp.message(Command("choose"))
async def choose_cmd(message: Message, command: CommandObject):
    options = [x.strip() for x in (command.args or "").split("|") if x.strip()]
    if len(options) < 2:
        await message.reply("Пример: /choose пицца | суши | бургеры")
        return
    await message.reply("🤔 Мой выбор: <b>" + esc(random.choice(options)) + "</b>")


@dp.message(Command("truth"))
async def truth_cmd(message: Message):
    await message.reply("💬 <b>Правда:</b> " + random.choice(TRUTHS))


@dp.message(Command("dare"))
async def dare_cmd(message: Message):
    await message.reply("🔥 <b>Действие:</b> " + random.choice(DARES))


QUIZ_TOPICS = ["история", "география", "физика", "химия", "биология", "астрономия", "литература", "музыка",
               "кино", "искусство", "математика", "логика", "технологии и программирование", "языки и этимология",
               "спорт", "мифология", "медицина", "экономика", "архитектура", "наука и изобретения", "еда и кулинария",
               "философия", "игры и киберспорт"]
quiz_recent = defaultdict(lambda: deque(maxlen=40))   # chat_id -> последние вопросы, чтобы не повторялись
QUIZ_XP = 30
QUIZ_COOLDOWN = 15          # секунд между запусками /quiz в одном чате
quiz_last_start = {}


async def generate_quiz(chat_id, topic=""):
    """Сложный вопрос с четырьмя вариантами от ИИ. Возвращает (вопрос, варианты, индекс, пояснение) или None."""
    if not GROQ_API_KEY:
        return None
    topic = topic.strip()[:60] or random.choice(QUIZ_TOPICS)
    seen = "; ".join(list(quiz_recent[chat_id])[-15:])
    prompt = (
        f"Составь один ОЧЕНЬ СЛОЖНЫЙ вопрос викторины по теме: {topic}.\n"
        "Сложность: уровень знатока, который знает тему намного глубже среднего человека. Не бери общеизвестные факты, "
        "популярные школьные вопросы и то, что угадывается здравым смыслом. Нужен конкретный проверяемый факт, "
        "дата, имя, число, термин или следствие, до которого надо додуматься или реально знать.\n"
        "Четыре варианта ответа: один верный и три правдоподобных, близких по смыслу и формату, чтобы не угадать "
        "по виду. Верный вариант ставь на случайную позицию. Все факты должны быть точными, спорных вопросов не бери. "
        "Без эмодзи. Каждый вариант короче 60 символов, вопрос короче 250.\n"
        + (f"Не повторяй эти вопросы: {seen}\n" if seen else "")
        + 'Верни ТОЛЬКО JSON без пояснений вокруг: {"question": "...", "options": ["...", "...", "...", "..."], '
          '"correct": 0, "explanation": "одно предложение, почему это верно"} где correct это индекс верного варианта от 0 до 3.'
    )
    for _ in range(2):
        try:
            raw = await _groq([{"role": "user", "content": prompt}], temperature=0.9, max_tokens=700)
            data = json.loads(re.search(r"\{.*\}", raw, re.S).group(0))
            q = str(data["question"]).strip()
            opts = [str(o).strip() for o in data["options"]]
            correct = int(data["correct"])
            if len(opts) != 4 or len(set(o.lower() for o in opts)) != 4 or not 0 <= correct <= 3 or not q:
                continue
            if any(not o or len(o) > 60 for o in opts) or len(q) > 300:
                continue
            quiz_recent[chat_id].append(q[:80])
            return q, opts, correct, str(data.get("explanation", "")).strip()[:250]
        except Exception:
            log.exception("Quiz generation failed")
    return None


@dp.message(Command("quiz"))
async def quiz_cmd(message: Message, command: CommandObject):
    chat_id = message.chat.id
    remain = QUIZ_COOLDOWN - (time.monotonic() - quiz_last_start.get(chat_id, -1e9))
    if remain > 0:
        await message.reply(f"Следующую викторину можно запустить через {int(remain) + 1} сек.")
        return
    quiz_last_start[chat_id] = time.monotonic()
    topic = (command.args or "").strip()
    status = await message.reply("Придумываю вопрос…")
    generated = await generate_quiz(chat_id, topic)
    explanation = ""
    if generated:
        q, options, correct, explanation = generated
    else:
        q, options, correct = random.choice(QUIZZES)
    quiz_games[chat_id] = {
        "answer": options[correct].lower(), "expires": time.monotonic() + 120,
        "host": message.from_user.id, "options": options, "correct_index": correct,
        "explanation": explanation, "tried": set(), "xp": QUIZ_XP if generated else 10,
    }
    rows = [[InlineKeyboardButton(text=option, callback_data=f"quiz:{chat_id}:{index}")]
            for index, option in enumerate(options)]
    head = "🧠 <b>Викторина</b>" + (f" · {esc(topic)}" if topic and generated else "")
    sub = f"За верный ответ +{quiz_games[chat_id]['xp']} XP. На раунд 2 минуты, на человека одна попытка."
    await status.edit_text(f"{head}\n\n{esc(q)}\n\n<i>{sub}</i>", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@dp.callback_query(F.data.startswith("quiz:"))
async def quiz_callback(callback: CallbackQuery):
    try:
        _, chat_raw, index_raw = callback.data.split(":")
        chat_id, index = int(chat_raw), int(index_raw)
        game = quiz_games.get(chat_id)
        if not game or time.monotonic() > game["expires"]:
            quiz_games.pop(chat_id, None)
            await callback.answer("Раунд уже закончился.", show_alert=True)
            return
        uid = callback.from_user.id
        if uid in game["tried"]:
            await callback.answer("Ты уже отвечал в этом раунде.", show_alert=True)
            return
        game["tried"].add(uid)
        if index == game["correct_index"]:
            user_stats[uid]["wins"] += 1
            user_stats[uid]["xp"] += game["xp"]
            extra = f"\n{esc(game['explanation'])}" if game.get("explanation") else ""
            await callback.message.edit_text(
                f"✅ Верно, {esc(callback.from_user.first_name)}. +{game['xp']} XP.\nОтвет: <b>{esc(game['options'][index])}</b>{extra}")
            quiz_games.pop(chat_id, None)
        else:
            await callback.answer("Неверно. В этом раунде у тебя больше нет попыток.", show_alert=True)
    except Exception:
        log.exception("Quiz callback failed")
        await callback.answer("Не удалось обработать ответ.")


@dp.message(Command("guess"))
async def guess_cmd(message: Message, command: CommandObject):
    chat_id = message.chat.id
    if not (command.args or "").strip():
        number = random.randint(1, 100)
        guess_games[chat_id] = {"number": number, "expires": time.monotonic() + 120}
        await message.reply("🔢 Я загадал число от 1 до 100. У тебя 2 минуты — пиши число!")
        return
    game = guess_games.get(chat_id)
    if not game or time.monotonic() > game["expires"]:
        await message.reply("Сначала запусти игру: /guess")
        return
    try:
        value = int(command.args.strip())
    except ValueError:
        await message.reply("Нужно целое число.")
        return
    if not 1 <= value <= 100:
        await message.reply("Число должно быть от 1 до 100.")
    elif value == game["number"]:
        guess_games.pop(chat_id, None)
        user_stats[message.from_user.id]["wins"] += 1
        user_stats[message.from_user.id]["xp"] += 15
        await message.reply(f"🎉 Угадал! +15 XP, {mention(message.from_user)}!")
    elif value < game["number"]:
        await message.reply("⬆️ Моё число больше!")
    else:
        await message.reply("⬇️ Моё число меньше!")


@dp.message(Command("hangman"))
async def hangman_cmd(message: Message):
    word = random.choice(HANGMAN_WORDS)
    hangman_games[message.chat.id] = {"word": word, "used": set(), "mistakes": 0, "expires": time.monotonic() + 300}
    await message.answer("🎭 <b>Виселица!</b>\nОтправляй по одной букве. 5 минут на раунд.\n\n" + "_ " * len(word))


@dp.message(Command("ttt"))
async def ttt_cmd(message: Message):
    board = [" "] * 9
    ttt_games[message.chat.id] = {"board": board, "user": message.from_user.id, "expires": time.monotonic() + 180}
    await send_ttt_board(message, board, "Твой ход — ты ❌, я ⭕.")


async def send_ttt_board(message, board, text):
    buttons = []
    for row in range(3):
        buttons.append([
            InlineKeyboardButton(
                text=board[row * 3 + col] if board[row * 3 + col] != " " else "·",
                callback_data=f"ttt:{message.chat.id}:{row * 3 + col}",
            )
            for col in range(3)
        ])
    await message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))


def ttt_winner(board):
    lines = [(0,1,2),(3,4,5),(6,7,8),(0,3,6),(1,4,7),(2,5,8),(0,4,8),(2,4,6)]
    for a,b,c in lines:
        if board[a] != " " and board[a] == board[b] == board[c]:
            return board[a]
    return "draw" if " " not in board else None


@dp.callback_query(F.data.startswith("ttt:"))
async def ttt_callback(callback: CallbackQuery):
    try:
        _, chat_raw, pos_raw = callback.data.split(":")
        chat_id, pos = int(chat_raw), int(pos_raw)
        game = ttt_games.get(chat_id)
        if not game or time.monotonic() > game["expires"]:
            ttt_games.pop(chat_id, None)
            await callback.answer("Игра закончилась.", show_alert=True)
            return
        if callback.from_user.id != game["user"]:
            await callback.answer("Это не твоя партия 🙂", show_alert=True)
            return
        board = game["board"]
        if board[pos] != " ":
            await callback.answer("Клетка занята.")
            return
        board[pos] = "❌"
        winner = ttt_winner(board)
        if winner:
            ttt_games.pop(chat_id, None)
            text = "🎉 Ты победил!" if winner == "❌" else "🤝 Ничья!"
            if winner == "❌":
                user_stats[callback.from_user.id]["wins"] += 1
                user_stats[callback.from_user.id]["xp"] += 20
            await callback.message.edit_text(text, reply_markup=None)
            await callback.message.answer("Финальная доска:\n" + "\n".join(" | ".join(board[i:i+3]) for i in (0,3,6)))
            await callback.answer()
            return
        free = [i for i, v in enumerate(board) if v == " "]
        if free:
            # Бот предпочитает выигрыш, затем блокирует немедленную победу игрока.
            move = None
            for mark in ("⭕", "❌"):
                for p in free:
                    board[p] = mark
                    if ttt_winner(board) == mark:
                        move = p
                        break
                    board[p] = " "
                if move is not None:
                    break
            if move is None:
                move = random.choice(free)
            board[move] = "⭕"
        winner = ttt_winner(board)
        if winner:
            ttt_games.pop(chat_id, None)
            await callback.message.edit_text("🤖 Я выиграл! Реванш? /ttt", reply_markup=None)
            await callback.message.answer("\n".join(" | ".join(board[i:i+3]) for i in (0,3,6)))
        else:
            buttons = [[InlineKeyboardButton(text=board[r*3+c] if board[r*3+c] != " " else "·", callback_data=f"ttt:{chat_id}:{r*3+c}") for c in range(3)] for r in range(3)]
            await callback.message.edit_reply_markup(reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
            await callback.answer("Твой ход!")
    except Exception:
        log.exception("TTT callback failed")
        await callback.answer("Ошибка игры.")


@dp.message(Command("rps"))
async def rps_cmd(message: Message, command: CommandObject):
    choice = (command.args or "").strip().lower()
    aliases = {"к": "камень", "н": "ножницы", "б": "бумага"}
    choice = aliases.get(choice, choice)
    if choice not in RPS_EMOJI:
        await message.reply("Выбери: /rps камень, /rps ножницы или /rps бумага")
        return
    bot_choice = random.choice(list(RPS_EMOJI))
    if choice == bot_choice:
        result = "Ничья!"
    elif RPS_BEATS[choice] == bot_choice:
        result = "Ты победил! +5 XP 🎉"
        user_stats[message.from_user.id]["wins"] += 1
        user_stats[message.from_user.id]["xp"] += 5
    else:
        result = "В этот раз я победил 😎"
    await message.reply(f"{RPS_EMOJI[choice]} Ты — <b>{choice}</b>\n{RPS_EMOJI[bot_choice]} Я — <b>{bot_choice}</b>\n\n{result}")


@dp.message(Command("duel"))
async def duel_cmd(message: Message):
    if not message.reply_to_message or not message.reply_to_message.from_user:
        await message.reply("Ответь командой /duel на сообщение участника, чтобы вызвать его на дуэль.")
        return
    opponent = message.reply_to_message.from_user
    if opponent.is_bot or opponent.id == message.from_user.id:
        await message.reply("С этим соперником дуэль не получится 🙂")
        return
    key = (message.chat.id, opponent.id)
    duel_games[key] = {"challenger": message.from_user.id, "expires": time.monotonic() + 60}
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="⚔️ Принять", callback_data=f"duel:yes:{message.chat.id}:{opponent.id}"),
        InlineKeyboardButton(text="🙅 Отказаться", callback_data=f"duel:no:{message.chat.id}:{opponent.id}"),
    ]])
    await message.reply(f"{mention(opponent)}, тебя вызывает на дуэль {mention(message.from_user)}!", reply_markup=keyboard)


@dp.callback_query(F.data.startswith("duel:"))
async def duel_callback(callback: CallbackQuery):
    try:
        _, decision, chat_raw, opponent_raw = callback.data.split(":")
        chat_id, opponent_id = int(chat_raw), int(opponent_raw)
        key = (chat_id, opponent_id)
        game = duel_games.get(key)
        if not game or time.monotonic() > game["expires"]:
            duel_games.pop(key, None)
            await callback.answer("Вызов уже истёк.", show_alert=True)
            return
        if callback.from_user.id != opponent_id:
            await callback.answer("Ответить на вызов может только тот, кого вызвали.", show_alert=True)
            return
        duel_games.pop(key, None)
        if decision == "no":
            await callback.message.edit_text("Дуэль отклонена. Мир во всём чате 🕊")
        else:
            winner = random.choice([game["challenger"], opponent_id])
            user_stats[winner]["wins"] += 1
            user_stats[winner]["xp"] += 20
            await callback.message.edit_text(f"⚔️ Дуэль состоялась! Победитель: <a href='tg://user?id={winner}'>боец {winner}</a>! +20 XP")
        await callback.answer()
    except Exception:
        log.exception("Duel callback failed")
        await callback.answer("Не удалось обработать дуэль.")


@dp.message(Command("word"))
async def word_cmd(message: Message):
    await message.reply("🔤 Слово дня: <b>" + esc(random.choice(WORDS)) + "</b>\nПопробуй составить из него самое длинное слово!")


@dp.message(Command("wordchain"))
async def wordchain_cmd(message: Message, command: CommandObject):
    word = (command.args or "").strip().lower().replace("ё", "е")
    if not re.fullmatch(r"[а-я]{2,30}", word):
        await message.reply("Напиши слово кириллицей: /wordchain яблоко")
        return
    game = wordchain_games.get(message.chat.id)
    if not game:
        wordchain_games[message.chat.id] = {"last": word, "used": {word}, "expires": time.monotonic() + 180}
        await message.reply(f"🔗 Начали цепочку! Следующее слово должно начинаться на «{word[-1]}».")
        return
    if time.monotonic() > game["expires"]:
        wordchain_games.pop(message.chat.id, None)
        await message.reply("⏰ Цепочка истекла. Начни новую командой /wordchain слово.")
        return
    if word in game["used"] or word[0] != game["last"][-1]:
        await message.reply(f"Не подходит! Нужно новое слово на «{game['last'][-1]}».")
        return
    game["last"] = word
    game["used"].add(word)
    game["expires"] = time.monotonic() + 180
    user_stats[message.from_user.id]["xp"] += 2
    await message.reply(f"✅ Принято: <b>{esc(word)}</b>. Следующая буква — «{word[-1]}». +2 XP")


# ---------- Развлекательные и социальные команды ----------

@dp.message(Command("fact"))
async def fact_cmd(message: Message):
    await message.reply("🧠 " + random.choice(FACTS))


@dp.message(Command("animal"))
async def animal_cmd(message: Message):
    animal, description = random.choice(ANIMALS)
    await message.reply(f"🐾 Сегодня ты — <b>{animal}</b>!\n{esc(description)}")


@dp.message(Command("compliment"))
async def compliment_cmd(message: Message):
    target_user = message.reply_to_message.from_user if message.reply_to_message and message.reply_to_message.from_user else message.from_user
    await message.reply(f"💖 {mention(target_user)}, {random.choice(COMPLIMENTS)}")


@dp.message(Command("roast"))
async def roast_cmd(message: Message):
    target_user = message.reply_to_message.from_user if message.reply_to_message and message.reply_to_message.from_user else message.from_user
    await message.reply(f"🔥 {mention(target_user)}, {random.choice(ROASTS)}")


@dp.message(Command("rate"))
async def rate_cmd(message: Message):
    target_user = message.reply_to_message.from_user if message.reply_to_message and message.reply_to_message.from_user else message.from_user
    rating = random.randint(0, 100)
    await message.reply(f"📊 {mention(target_user)} на сегодня — <b>{rating}/100</b> баллов. " + ("Легенда!" if rating > 90 else "Есть куда расти 😄" if rating < 30 else "Вполне достойно!"))


@dp.message(Command("ship"))
async def ship_cmd(message: Message, command: CommandObject):
    if message.reply_to_message and message.reply_to_message.from_user:
        first = message.from_user
        second = message.reply_to_message.from_user
    else:
        first = message.from_user
        raw = (command.args or "").strip()
        if raw:
            second = None
            username = raw.lstrip("@")
            try:
                second = await bot.get_chat(username)
            except Exception:
                await message.reply("Не нашёл пользователя. Ответь /ship на его сообщение.")
                return
        else:
            await message.reply("Ответь /ship на сообщение другого участника.")
            return
    score = random.randint(0, 100)
    filled = round(score / 10)
    bar = "❤️" * filled + "🖤" * (10 - filled)
    name2 = getattr(second, "first_name", None) or getattr(second, "title", None) or "второй участник"
    await message.reply(f"💘 <b>Совместимость</b>\n{esc(display_name(first))} + {esc(name2)}\n{bar}\n<b>{score}%</b> — " + ("идеальная пара!" if score >= 85 else "искра есть!" if score >= 60 else "дружба — тоже прекрасно." if score >= 35 else "это будет интересный сюжет 😅"))


@dp.message(Command("profile", "me"))
async def profile_cmd(message: Message):
    user = message.from_user
    stats = user_stats[user.id]
    level = stats["xp"] // 100 + 1
    await message.reply(
        f"👤 <b>Профиль {esc(display_name(user))}</b>\n"
        f"⭐ Уровень: <b>{level}</b>\n"
        f"✨ Опыт: <b>{stats['xp']} XP</b>\n"
        f"💬 Сообщений замечено: <b>{stats['messages']}</b>\n"
        f"🏆 Побед: <b>{stats['wins']}</b>"
    )


@dp.message(Command("top", "leaderboard"))
async def top_cmd(message: Message):
    if not user_stats:
        await message.reply("Пока рейтинг пуст. Поиграем? /help")
        return
    rows = sorted(user_stats.items(), key=lambda item: (item[1]["xp"], item[1]["wins"]), reverse=True)[:10]
    lines = ["🏆 <b>Топ участников по XP</b>"]
    for index, (uid, stats) in enumerate(rows, 1):
        try:
            chat_member = await bot.get_chat_member(message.chat.id, uid)
            name = display_name(chat_member.user)
        except Exception:
            name = f"Участник {uid}"
        lines.append(f"{index}. {esc(name)} — <b>{stats['xp']} XP</b>")
    await message.reply("\n".join(lines))


@dp.message(Command("ai"))
async def ai_cmd(message: Message, command: CommandObject):
    prompt = (command.args or "").strip()
    if not prompt and message.reply_to_message:
        prompt = message.reply_to_message.text or message.reply_to_message.caption or ""
    await run_ai(message, prompt)



# ---------- .music: поиск и отправка аудио ----------
MUSIC_MAX_MB = 45
MUSIC_MAX_DURATION = 15 * 60
MUSIC_LINK_RE = re.compile(
    r"https?://(?:open\.spotify\.com|music\.apple\.com|music\.yandex\.\w+|"
    r"(?:www\.)?deezer\.com|link\.deezer\.com|vk\.com/audio|zvuk\.com)\S*",
    re.I,
)
music_pending = {}  # token -> результаты поиска и состояние загрузки


def _fmt_music_duration(seconds):
    try:
        seconds = int(seconds)
    except (TypeError, ValueError):
        return ""
    return f"{seconds // 60}:{seconds % 60:02d}"


async def _music_link_query(url):
    """Пытается получить название трека из ссылки на музыкальный сервис."""
    async with httpx.AsyncClient(
        timeout=15,
        follow_redirects=True,
        headers={"User-Agent": "Mozilla/5.0 (compatible; TelegramBot)"},
    ) as client:
        embed_title = None
        if "spotify.com" in url:
            try:
                response = await client.get(
                    "https://open.spotify.com/oembed", params={"url": url}
                )
                embed_title = response.json().get("title")
            except Exception:
                pass
        response = await client.get(url)
        response.raise_for_status()
        page = response.text

    def meta(name):
        pattern = (
            r'<meta[^>]+(?:property|name)=["\']'
            + re.escape(name)
            + r'["\'][^>]+content=["\']([^"\']+)'
        )
        match = re.search(pattern, page, re.I)
        return html.unescape(match.group(1)).strip() if match else ""

    title = meta("og:title") or embed_title or ""
    description = meta("og:description")
    artist = meta("music:musician_description") or ""
    if not artist and description and "spotify" in url:
        artist = description.split("·")[0].strip()
    query = (
        f"{artist} {title}".strip()
        if artist and artist.lower() not in title.lower()
        else title
    )
    query = re.sub(
        r"\s*[-|–]\s*(Spotify|Apple Music|Яндекс Музыка|Deezer|Звук).*$",
        "",
        query,
        flags=re.I,
    )
    return query[:120]


def _music_search_platform(prefix, query, count, tag):
    options = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": 20,
    }
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(f"{prefix}{count}:{query}", download=False)
    except Exception as exc:
        log.warning("Music search %s failed: %s", prefix, exc)
        return []
    results = []
    for entry in info.get("entries") or []:
        duration = int(entry.get("duration") or 0)
        url = entry.get("url") or entry.get("webpage_url")
        if prefix == "ytsearch" and entry.get("id"):
            url = f"https://www.youtube.com/watch?v={entry['id']}"
        if not url or (duration and duration > MUSIC_MAX_DURATION):
            continue
        title = entry.get("title") or "Без названия"
        uploader = entry.get("uploader") or ""
        if tag == "☁️" and uploader and uploader.lower() not in title.lower():
            title = f"{uploader} — {title}"
        results.append((url, title, duration, tag))
    return results


def _music_search(query):
    return _music_search_platform("scsearch", query, 10, "☁️")[:10]


def _music_results_text(query, items):
    lines = [f"🎵 <b>Результаты по запросу:</b> {esc(query)}\n"]
    for index, (_, title, duration, tag) in enumerate(items, 1):
        formatted = _fmt_music_duration(duration)
        lines.append(
            f"<b>{index}.</b> {tag} {esc(title[:70])}"
            + (f"  <i>{formatted}</i>" if formatted else "")
        )
    lines.append(
        "\n☁️ SoundCloud\n"
        "<i>Нажми на номер — выбранный трек скачается и придёт сюда.</i>"
    )
    return "\n".join(lines)


def _music_keyboard(token, count):
    buttons = [
        InlineKeyboardButton(
            text=str(index),
            callback_data=f"mus:{token}:{index - 1}",
        )
        for index in range(1, count + 1)
    ]
    rows = [buttons[index:index + 5] for index in range(0, len(buttons), 5)]
    rows.append([
        InlineKeyboardButton(text="✖️ Закрыть", callback_data=f"mus:{token}:x")
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _music_download(url, outdir):
    has_ffmpeg = bool(shutil.which("ffmpeg"))
    options = {
        "outtmpl": os.path.join(outdir, "%(id)s.%(ext)s"),
        "format": "bestaudio[ext=m4a]/bestaudio/best",
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "max_filesize": MUSIC_MAX_MB * 1024 * 1024,
        "retries": 2,
        "socket_timeout": 30,
    }
    if has_ffmpeg:
        options["postprocessors"] = [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": "192",
        }]
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=True)
        filepath = ydl.prepare_filename(info)
        if has_ffmpeg:
            filepath = os.path.splitext(filepath)[0] + ".mp3"
        artist = info.get("artist") or info.get("creator")
        track = info.get("track")
        if artist and track:
            title = f"{artist.split(',')[0]} - {track}"
        else:
            title = info.get("title") or "Аудио"
            uploader = (info.get("uploader") or "").replace(" - Topic", "")
            if uploader and not re.search(r" [-—–|] ", title) and "youtube" not in uploader.lower():
                title = f"{uploader} - {title}"
        return filepath, title


def _music_audio_metadata(raw):
    title_text = re.sub(
        r"\s*[\(\[](?:official|lyric|audio|video|клип|премьера|mv|hd|4k)[^\)\]]*[\)\]]",
        "",
        raw or "",
        flags=re.I,
    ).strip()
    for separator in (" - ", " — ", " – ", " | "):
        if separator in title_text:
            artist, track = title_text.split(separator, 1)
            return {
                "performer": artist.strip()[:64],
                "title": track.strip()[:64],
            }
    return {"performer": "BOBCHAT", "title": (title_text or "Аудио")[:64]}


@dp.message(Command("music"))
async def music_cmd(message: Message, command: CommandObject):
    query = (command.args or "").strip()[:120]
    if not query and message.reply_to_message:
        query = (message.reply_to_message.text or message.reply_to_message.caption or "").strip()[:200]
    if not query:
        await message.reply("⚠️ Напиши название или ссылку: <code>/music Кино Группа крови</code>")
        return
    if not YTDLP_OK:
        await message.reply("⚠️ Поиск музыки сейчас недоступен: не установлен yt-dlp.")
        return

    link_match = MUSIC_LINK_RE.search(query)
    if not link_match and message.reply_to_message:
        reply_text = message.reply_to_message.text or message.reply_to_message.caption or ""
        link_match = MUSIC_LINK_RE.search(reply_text)
    if link_match:
        status = await message.reply("🔗 <i>Определяю трек по ссылке…</i>")
        try:
            query = await _music_link_query(link_match.group(0))
        except Exception as exc:
            log.warning("Music link parsing failed: %s", exc)
            query = ""
        if not query:
            await status.edit_text(
                "⚠️ Не смог определить трек по ссылке. "
                "Напиши название: <code>/music исполнитель трек</code>"
            )
            return
    status = await message.reply(f"🔎 <i>Ищу «{esc(query)}» на SoundCloud…</i>")
    try:
        items = await asyncio.get_running_loop().run_in_executor(
            None, _music_search, query
        )
    except Exception:
        log.exception("Music search failed")
        items = []
    if not items:
        await status.edit_text(f"😕 Ничего не нашёл по запросу «{esc(query)}».")
        return

    now = time.time()
    for old_token in [
        token for token, value in music_pending.items()
        if now - value["ts"] > 3600
    ]:
        music_pending.pop(old_token, None)
    token = f"{random.getrandbits(40):010x}"
    music_pending[token] = {
        "owner": message.from_user.id if message.from_user else 0,
        "chat": message.chat.id,
        "items": items,
        "ts": now,
        "busy": False,
        "query": query,
    }
    try:
        await status.edit_text(
            _music_results_text(query, items),
            reply_markup=_music_keyboard(token, len(items)),
        )
    except Exception:
        music_pending.pop(token, None)
        log.exception("Could not display music search results")
        await status.edit_text("⚠️ Не удалось показать список. Попробуй ещё раз.")


@dp.callback_query(F.data.startswith("mus:"))
async def music_callback(call: CallbackQuery):
    try:
        _, token, selected = call.data.split(":")
    except ValueError:
        await call.answer()
        return
    item = music_pending.get(token)
    if not item:
        await call.answer("Список устарел — найди заново через /music", show_alert=True)
        return
    if not call.message or call.message.chat.id != item["chat"]:
        await call.answer()
        return
    if item["busy"]:
        await call.answer("Уже скачиваю…")
        return
    if selected == "x":
        music_pending.pop(token, None)
        try:
            await call.message.delete()
        except Exception:
            pass
        await call.answer()
        return
    try:
        url, title, _, _ = item["items"][int(selected)]
    except (ValueError, IndexError):
        await call.answer()
        return

    item["busy"] = True
    await call.answer(f"⏳ Скачиваю: {title[:50]}")
    try:
        await call.message.edit_text(f"⏳ <i>Скачиваю «{esc(title[:70])}»…</i>")
    except Exception:
        pass

    temp_dir = tempfile.mkdtemp(prefix="bobchat_music_")
    try:
        filepath, final_title = await asyncio.get_running_loop().run_in_executor(
            None, _music_download, url, temp_dir
        )
        if not os.path.isfile(filepath):
            raise RuntimeError("Загруженный файл не найден")
        size_mb = os.path.getsize(filepath) / (1024 * 1024)
        if size_mb > MUSIC_MAX_MB:
            raise RuntimeError(f"Файл слишком большой ({size_mb:.1f} МБ)")
        audio_file = FSInputFile(filepath)
        caption = f"🎵 <b>{esc(final_title) or 'Аудио'}</b>"
        extension = os.path.splitext(filepath)[1].lower()
        if extension in (".mp3", ".m4a"):
            await call.message.answer_audio(
                audio_file,
                caption=caption,
                **_music_audio_metadata(final_title),
            )
        else:
            await call.message.answer_document(audio_file, caption=caption)
        music_pending.pop(token, None)
        try:
            await call.message.delete()
        except Exception:
            pass
    except Exception as exc:
        log.exception("Music download failed")
        try:
            await call.message.edit_text(
                _music_results_text(item["query"], item["items"])
                + f"\n\n⚠️ Не удалось скачать: <code>{esc(str(exc)[:150])}</code>",
                reply_markup=_music_keyboard(token, len(item["items"])),
            )
        except Exception:
            pass
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
        item["busy"] = False



# ---------- Приветствия, антифлуд, триггеры и ИИ по ответу ----------

economy.setup(dp, MEMORY_DB, OWNER_IDS)


@dp.message(F.new_chat_members)
async def welcome_new_members(message: Message):
    if not chat_settings[message.chat.id]["welcome"]:
        return
    me = await bot.get_me()
    template = welcome_templates.get(message.chat.id)
    for member in message.new_chat_members:
        if member.id == me.id:
            continue
        if template:
            await message.answer(render_welcome(template, member, message.chat.title))
        else:
            await message.answer(f"👋 Добро пожаловать, {mention(member)}! Осваивайся и загляни в /help.")


@dp.message(F.text)
async def text_router(message: Message):
    if not message.from_user or message.from_user.is_bot:
        return
    text = message.text.strip()
    if not text or text.startswith("/"):
        return
    uid, chat_id = message.from_user.id, message.chat.id
    add_xp(uid, 1)
    remember(chat_id, uid, display_name(message.from_user), text)

    # Игровые ходы по обычному тексту.
    hangman = hangman_games.get(chat_id)
    if hangman and time.monotonic() < hangman["expires"] and re.fullmatch(r"[а-яёА-ЯЁ]", text):
        letter = text.lower().replace("ё", "е")
        word = hangman["word"].replace("ё", "е")
        if letter in hangman["used"]:
            await message.reply("Эту букву уже называли.")
            return
        hangman["used"].add(letter)
        if letter not in word:
            hangman["mistakes"] += 1
        shown = " ".join(ch if ch in hangman["used"] else "＿" for ch in word)
        misses = hangman["mistakes"]
        if all(ch in hangman["used"] for ch in word):
            hangman_games.pop(chat_id, None)
            user_stats[uid]["wins"] += 1
            user_stats[uid]["xp"] += 20
            await message.reply(f"🎉 Победа! Слово: <b>{esc(hangman['word'])}</b>. +20 XP")
        elif misses >= 6:
            hangman_games.pop(chat_id, None)
            await message.reply(f"💀 Виселица завершена!\n{HANGMAN_PICS[-1]}\nСлово было: <b>{esc(hangman['word'])}</b>")
        else:
            await message.reply(f"{HANGMAN_PICS[misses]}\n\n{shown}\nОшибок: {misses}/6\nБуквы: {esc(', '.join(sorted(hangman['used'])))}")
        return

    # Ответы в викторине и игре в число.
    quiz = quiz_games.get(chat_id)
    if quiz and time.monotonic() < quiz["expires"] and text.lower().strip(" .!?") == quiz["answer"]:
        quiz_games.pop(chat_id, None)
        user_stats[uid]["wins"] += 1
        user_stats[uid]["xp"] += quiz.get("xp", 10)
        await message.reply(f"✅ Верно, {mention(message.from_user)}! +{quiz.get('xp', 10)} XP")
        return

    guess = guess_games.get(chat_id)
    if guess and time.monotonic() < guess["expires"] and text.isdigit():
        value = int(text)
        if value == guess["number"]:
            guess_games.pop(chat_id, None)
            user_stats[uid]["wins"] += 1
            user_stats[uid]["xp"] += 15
            await message.reply(f"🎉 Угадал! +15 XP, {mention(message.from_user)}!")
        elif 1 <= value <= 100:
            await message.reply("⬆️ Больше!" if value < guess["number"] else "⬇️ Меньше!")
        return

    lower = text.lower()
    if lower == "мой факт":
        await message.reply("🧠 " + random.choice(FACTS))
        return
    if lower in ("моё животное", "мое животное"):
        animal, description = random.choice(ANIMALS)
        await message.reply(f"🐾 Сегодня ты — <b>{animal}</b>!\n{esc(description)}")
        return
    if lower in ("бобчат", "bobchat"):
        await message.reply("На связи.")
        return
    if lower.startswith("бобчат,") and chat_settings[chat_id]["ai"]:
        await run_ai(message, text.split(",", 1)[1].strip())
        return

    if message.reply_to_message and message.reply_to_message.from_user and chat_settings[chat_id]["ai"]:
        me = await bot.get_me()
        if message.reply_to_message.from_user.id == me.id:
            await run_ai(message, text)


# ---------- Антиспам ----------
from aiogram import BaseMiddleware

SPAM_GAP_ANY = 1.0       # 3 любых сообщения подряд, интервал между соседними не больше 1 с
# 3 одинаковых сообщения подряд ловятся при любом интервале
SPAM_GAP_STICKER = 2.0   # 3 стикера подряд, интервал не больше 2 с
SPAM_COUNT = 3
SPAM_BLOCK_SECONDS = 5   # после срабатывания все сообщения человека удаляются столько секунд
SPAM_WORD_MIN = 4        # слова от 4 букв: 3 сообщения с ним за 10 с
SPAM_SHORT_COUNT = 5     # короче 4 букв («да», «а»): 5 сообщений за 10 с
SPAM_CHAR_RUN = 30       # одна буква подряд 30 раз и больше
SPAM_WORD_COUNT = 3      # повторённые 3 и больше раз
SPAM_WORD_WINDOW = 10.0  # за 10 секунд
spam_words = defaultdict(deque)   # (chat, user) -> (время, слово, id сообщения)
spam_test_users = set()   # админы, на которых антиспам включён для проверки (/spamtest)
spam_blocked = {}        # (chat, user) -> до какого момента (monotonic) удаляем всё
spam_history = defaultdict(lambda: deque(maxlen=SPAM_COUNT))   # (chat, user) -> (время, вид, текст, id сообщения)


def _spam_kind(message):
    if message.sticker:
        return "sticker", ""
    text = (message.text or message.caption or "").strip().lower()
    return "other", re.sub(r"\s+", " ", text)


def _spam_word_ids(key, message, now):
    """Слово длиннее 4 букв, встреченное 3+ раза за 10 с (в одном или нескольких сообщениях)."""
    text = (message.text or message.caption or "").lower().replace("ё", "е")
    if re.search(r"(.)\1{%d,}" % (SPAM_CHAR_RUN - 1), text.replace(" ", "")) and re.search(r"[a-zа-я]", text):
        return [message.message_id]
    words = re.findall(r"[a-zа-я0-9]+", text)
    dq = spam_words[key]
    while dq and now - dq[0][0] > SPAM_WORD_WINDOW:
        dq.popleft()
    for w in set(words):      # считаем сообщения, а не повторы внутри одного
        dq.append((now, w, message.message_id))
    for w in set(words):
        hits = [e for e in dq if e[1] == w]
        if len(hits) >= (SPAM_WORD_COUNT if len(w) >= SPAM_WORD_MIN else SPAM_SHORT_COUNT):
            return sorted({e[2] for e in hits})
    return None


def _spam_chain(hist):
    """Возвращает список сообщений серии, если последние SPAM_COUNT нарушают правило."""
    if len(hist) < SPAM_COUNT:
        return None
    last = list(hist)
    gaps = [last[i + 1][0] - last[i][0] for i in range(SPAM_COUNT - 1)]
    kinds = {m[1] for m in last}
    if kinds == {"sticker"} and all(g <= SPAM_GAP_STICKER for g in gaps):
        return last
    texts = {m[2] for m in last}
    if kinds == {"other"} and len(texts) == 1 and next(iter(texts)):   # одинаковые: интервал не важен
        return last
    if all(g <= SPAM_GAP_ANY for g in gaps):
        return last
    return None


def _sec_word(n):
    if n % 10 == 1 and n % 100 != 11:
        return "секунда"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return "секунды"
    return "секунд"


async def _spam_countdown(chat_id, user, until):
    text = lambda n: f"{mention(user)}, вам запрещено говорить за спам, осталось: {n} {_sec_word(n)}"
    try:
        note = await bot.send_message(chat_id, text(SPAM_BLOCK_SECONDS))
    except (TelegramBadRequest, TelegramForbiddenError):
        return
    try:
        while True:
            left = int(until - time.monotonic() + 0.99)
            if left <= 0:
                break
            await asyncio.sleep(1)
            left = int(until - time.monotonic() + 0.5)
            if left <= 0:
                break
            try:
                await note.edit_text(text(left))
            except TelegramBadRequest:
                pass
    finally:
        try:
            await note.delete()
        except (TelegramBadRequest, TelegramForbiddenError):
            pass


class AntiSpam(BaseMiddleware):
    async def __call__(self, handler, event, data):
        m = event
        if (m.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP) and m.from_user and not m.from_user.is_bot
                and chat_settings[m.chat.id]["antispam"]):
            kind, norm = _spam_kind(m)
            key = (m.chat.id, m.from_user.id)
            if time.monotonic() < spam_blocked.get(key, 0):
                try:
                    await m.delete()
                except (TelegramBadRequest, TelegramForbiddenError):
                    pass
                return
            hist = spam_history[key]
            now = time.monotonic()
            hist.append((now, kind, norm, m.message_id))
            chain = _spam_chain(hist)
            ids = [c[3] for c in chain] if chain else _spam_word_ids(key, m, now)
            exempt = ids and m.from_user.id not in spam_test_users and await is_admin(m, m.from_user.id)
            if ids and exempt:
                log.info("Антиспам: сработал на админа %s в чате %s, пропускаю (для проверки: /spamtest)",
                         m.from_user.id, m.chat.id)
            if ids and not exempt:
                until = time.monotonic() + SPAM_BLOCK_SECONDS
                spam_blocked[key] = until
                hist.clear()
                spam_words[key].clear()
                try:
                    await bot.delete_messages(m.chat.id, ids)
                except (TelegramBadRequest, TelegramForbiddenError):
                    log.info("Антиспам не смог удалить сообщения в чате %s", m.chat.id)
                asyncio.create_task(_spam_countdown(m.chat.id, m.from_user, until))
                return
        return await handler(event, data)


dp.message.outer_middleware(AntiSpam())


@dp.message(Command("spamtest"))
async def spamtest_cmd(message: Message):
    if not message.from_user or not await is_admin(message, message.from_user.id):
        return
    uid = message.from_user.id
    if uid in spam_test_users:
        spam_test_users.discard(uid)
        await message.reply("Проверка антиспама выключена: администраторов бот снова не трогает.")
    else:
        spam_test_users.add(uid)
        await message.reply("Проверка антиспама включена: на тебя правила действуют так же, как на всех. "
                            "Повтори команду, чтобы выключить.")


@dp.errors()
async def error_handler(event):
    log.error("Unhandled update error: %r", event.exception, exc_info=event.exception)


async def main():
    me = await bot.get_me()
    log.info("Starting BobChat as @%s", me.username)
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        log.info("BobChat stopped")
