import asyncio
import logging
import os
import random
import re
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from html import escape

import httpx
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatMemberStatus, ChatType, ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandObject
from aiogram.types import Message, ChatPermissions
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("bobchat")

TOKEN = os.getenv("BOT_TOKEN", "").strip()
AI_KEY = os.getenv("GROQ_API_KEY", "").strip()
AI_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
AI_URL = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
OWNER_IDS = {int(x) for x in os.getenv("OWNER_IDS", "").split(",") if x.strip().lstrip("-").isdigit()}
WARN_LIMIT = max(2, int(os.getenv("WARN_LIMIT", "3")))
FLOOD_LIMIT = max(3, int(os.getenv("FLOOD_LIMIT", "6")))
FLOOD_SECONDS = max(2, int(os.getenv("FLOOD_SECONDS", "8")))
MUTE_MINUTES = max(1, int(os.getenv("MUTE_MINUTES", "10")))
AI_COOLDOWN = max(0, int(os.getenv("AI_COOLDOWN", "8")))
if not TOKEN:
    raise RuntimeError("Укажи BOT_TOKEN в переменных окружения")

bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()
warns = defaultdict(list)
flood = defaultdict(deque)
last_text = {}
ai_used = defaultdict(float)
settings = defaultdict(lambda: {"antispam": True, "welcome": True, "ai": True})
scores = defaultdict(int)
quiz = {}

def safe(s):
    return escape(str(s or ""))

def who(user):
    name = " ".join(x for x in (user.first_name, user.last_name) if x) or "Участник"
    return f'<a href="tg://user?id={user.id}">{safe(name)}</a>'

async def admin(message, uid=None):
    uid = uid or (message.from_user.id if message.from_user else 0)
    if uid in OWNER_IDS:
        return True
    try:
        m = await bot.get_chat_member(message.chat.id, uid)
        return m.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR)
    except (TelegramBadRequest, TelegramForbiddenError):
        return False

async def admin_only(message):
    if not await admin(message):
        await message.reply("⛔ Команда доступна только администраторам.")
        return False
    return True

async def target(message, command):
    if message.reply_to_message and message.reply_to_message.from_user:
        return message.reply_to_message.from_user.id, (command.args or "").strip()
    parts = (command.args or "").split(maxsplit=1)
    if parts and parts[0].isdigit():
        return int(parts[0]), parts[1] if len(parts) > 1 else ""
    await message.reply("Ответь на сообщение участника или укажи его числовой ID.")
    return None, ""

def duration(raw):
    m = re.match(r"^(\d+)([smhd])?$", raw.strip().lower())
    if not m:
        return MUTE_MINUTES * 60, raw
    return min(max(int(m.group(1)) * {"s":1,"m":60,"h":3600,"d":86400}[m.group(2) or "m"], 30), 366*86400), ""

async def ask_ai(prompt, name):
    if not AI_KEY:
        return "ИИ пока не настроен: добавь ключ в переменные окружения."
    payload = {"model": AI_MODEL, "messages": [
        {"role":"system","content":"Ты BobChat — дружелюбный помощник группового чата. Отвечай по-русски, кратко и естественно. Не выдумывай факты."},
        {"role":"user","content":f"Сообщение от {name}: {prompt[:4000]}"}],
        "temperature":0.8,"max_tokens":700}
    async with httpx.AsyncClient(timeout=45) as client:
        r = await client.post(f"{AI_URL}/chat/completions",
            headers={"Authorization":f"Bearer {AI_KEY}"}, json=payload)
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"].strip()

async def run_ai(message, prompt):
    uid = message.from_user.id if message.from_user else 0
    remain = AI_COOLDOWN - (time.monotonic() - ai_used[uid])
    if remain > 0:
        await message.reply(f"⏳ Подожди {remain:.1f} сек.")
        return
    ai_used[uid] = time.monotonic()
    status = await message.reply("🤖 Думаю…")
    try:
        answer = await ask_ai(prompt, message.from_user.first_name if message.from_user else "Участник")
        await status.edit_text(safe(answer[:3900]))
    except Exception:
        log.exception("AI request failed")
        await status.edit_text("⚠️ ИИ временно недоступен. Попробуй позже.")

@dp.message(Command("start"))
async def start(m):
    await m.answer("👋 <b>Привет! Я BobChat.</b> Модерация, антиспам, мини-игры и ИИ. Напиши /help.")

@dp.message(Command("help"))
async def help_cmd(m):
    await m.answer(
        "<b>🛡 Модерация</b>\n/warn /warns /unwarn — предупреждения\n"
        "/mute [время] [причина] /unmute\n/ban /unban ID /kick\n"
        "/purge — ответом на сообщение /lock /unlock\n"
        "/antispam_on /antispam_off /welcome_on /welcome_off\n/settings\n\n"
        "<b>🎮 Развлечения</b>\n/roll [максимум] /coin /8ball вопрос\n"
        "/choose вариант | вариант /truth /dare /quiz /guess число\n"
        "«мой факт», «моё животное»\n\n<b>🤖 ИИ</b>\n/ai вопрос или ответь на сообщение бота.")

@dp.message(Command("settings"))
async def settings_cmd(m):
    s = settings[m.chat.id]
    await m.answer(f"⚙️ Антиспам: {'вкл' if s['antispam'] else 'выкл'}\nПриветствия: {'вкл' if s['welcome'] else 'выкл'}\nИИ: {'вкл' if s['ai'] else 'выкл'}\nПредупреждений до автобана: {WARN_LIMIT}\nНастройки и счёт хранятся в памяти и сбрасываются после перезапуска.")

@dp.message(Command("warn"))
async def warn_cmd(m, c: CommandObject):
    if not await admin_only(m): return
    uid, reason = await target(m,c)
    if uid is None: return
    if m.from_user and uid == m.from_user.id:
        await m.reply("Самому себе предупреждение не выдать 🙂"); return
    key=(m.chat.id,uid); warns[key].append(reason or "Причина не указана")
    count=len(warns[key])
    if count >= WARN_LIMIT:
        try:
            await bot.ban_chat_member(m.chat.id,uid)
            await m.answer(f"🚫 <code>{uid}</code> заблокирован: {count}/{WARN_LIMIT} предупреждений.")
            warns.pop(key,None)
        except TelegramBadRequest as e:
            await m.answer(f"Предупреждение выдано, но автобан не выполнен: {safe(e)}")
    else:
        await m.answer(f"⚠️ Предупреждение {count}/{WARN_LIMIT} участнику <code>{uid}</code>. {safe(reason or 'Причина не указана')}")

@dp.message(Command("warns"))
async def warns_cmd(m,c: CommandObject):
    uid,_=await target(m,c)
    if uid is None:return
    items=warns[(m.chat.id,uid)]
    await m.reply("✅ Предупреждений нет." if not items else f"⚠️ <b>{len(items)}/{WARN_LIMIT}</b>\n" + "\n".join(f"{i}. {safe(x)}" for i,x in enumerate(items,1)))

@dp.message(Command("unwarn"))
async def unwarn_cmd(m,c: CommandObject):
    if not await admin_only(m):return
    uid,_=await target(m,c)
    if uid is None:return
    if warns[(m.chat.id,uid)]:warns[(m.chat.id,uid)].pop()
    await m.reply(f"✅ Предупреждения участника <code>{uid}</code>: {len(warns[(m.chat.id,uid)])}")

@dp.message(Command("mute"))
async def mute_cmd(m,c: CommandObject):
    if not await admin_only(m):return
    uid,rest=await target(m,c)
    if uid is None:return
    parts=rest.split(maxsplit=1); seconds,reason=duration(parts[0]) if parts else (MUTE_MINUTES*60,"")
    if len(parts)>1:reason=parts[1]
    try:
        await bot.restrict_chat_member(m.chat.id,uid,permissions=ChatPermissions(can_send_messages=False),
            until_date=datetime.now(timezone.utc)+timedelta(seconds=seconds))
        await m.reply(f"🔇 Участник <code>{uid}</code> ограничен на {seconds//60} мин. {safe(reason)}")
    except TelegramBadRequest as e:await m.reply(f"Не удалось выдать мут: {safe(e)}")

@dp.message(Command("unmute"))
async def unmute_cmd(m,c: CommandObject):
    if not await admin_only(m):return
    uid,_=await target(m,c)
    if uid is None:return
    try:
        await bot.restrict_chat_member(m.chat.id,uid,permissions=ChatPermissions(can_send_messages=True,can_send_audios=True,can_send_documents=True,can_send_photos=True,can_send_videos=True,can_send_video_notes=True,can_send_voice_notes=True,can_send_polls=True,can_send_other_messages=True,can_add_web_page_previews=True))
        await m.reply(f"🔊 Мут снят: <code>{uid}</code>")
    except TelegramBadRequest as e:await m.reply(f"Не удалось снять мут: {safe(e)}")

@dp.message(Command("ban","kick"))
async def ban_kick(m,c: CommandObject):
    if not await admin_only(m):return
    uid,_=await target(m,c)
    if uid is None:return
    try:
        await bot.ban_chat_member(m.chat.id,uid)
        if c.command=="kick":await bot.unban_chat_member(m.chat.id,uid,only_if_banned=True)
        await m.reply(("👢 Исключён: " if c.command=="kick" else "🚫 Заблокирован: ")+f"<code>{uid}</code>")
    except TelegramBadRequest as e:await m.reply(f"Не удалось выполнить: {safe(e)}")

@dp.message(Command("unban"))
async def unban_cmd(m,c: CommandObject):
    if not await admin_only(m):return
    if not (c.args or "").strip().isdigit():await m.reply("Использование: /unban ID");return
    try:
        await bot.unban_chat_member(m.chat.id,int(c.args.strip()),only_if_banned=True);await m.reply("✅ Разбан выполнен.")
    except TelegramBadRequest as e:await m.reply(f"Не удалось разбанить: {safe(e)}")

@dp.message(Command("lock"))
async def lock(m):
    if not await admin_only(m):return
    try:await bot.set_chat_permissions(m.chat.id,ChatPermissions(can_send_messages=False));await m.reply("🔒 Чат закрыт.")
    except TelegramBadRequest as e:await m.reply(f"Ошибка: {safe(e)}")

@dp.message(Command("unlock"))
async def unlock(m):
    if not await admin_only(m):return
    try:
        await bot.set_chat_permissions(m.chat.id,ChatPermissions(can_send_messages=True,can_send_audios=True,can_send_documents=True,can_send_photos=True,can_send_videos=True,can_send_video_notes=True,can_send_voice_notes=True,can_send_polls=True,can_send_other_messages=True,can_add_web_page_previews=True))
        await m.reply("🔓 Чат открыт.")
    except TelegramBadRequest as e:await m.reply(f"Ошибка: {safe(e)}")

@dp.message(Command("purge"))
async def purge(m):
    if not await admin_only(m):return
    if not m.reply_to_message:await m.reply("Ответь на сообщение, с которого начать удаление.");return
    deleted=0
    for mid in range(m.reply_to_message.message_id,m.message_id+1):
        try:await bot.delete_message(m.chat.id,mid);deleted+=1
        except TelegramBadRequest:pass
    await m.answer(f"🧹 Удалено: {deleted}")

@dp.message(Command("antispam_on","antispam_off","welcome_on","welcome_off"))
async def toggles(m):
    if not await admin_only(m):return
    key="antispam" if "antispam" in m.text else "welcome"
    value=m.text.endswith("on");settings[m.chat.id][key]=value
    await m.reply(f"✅ {key}: {'включено' if value else 'выключено'}")

@dp.message(Command("roll"))
async def roll(m,c:CommandObject):
    try:n=max(2,min(int(c.args or "100"),1000000))
    except ValueError:n=100
    await m.reply(f"🎲 Выпало: <b>{random.randint(1,n)}</b> из {n}")

@dp.message(Command("coin"))
async def coin(m):await m.reply(random.choice(["🪙 Орёл!","🪙 Решка!"]))

@dp.message(Command("8ball"))
async def ball(m,c:CommandObject):
    if not (c.args or "").strip():await m.reply("Добавь вопрос после /8ball.");return
    await m.reply("🎱 "+random.choice(["Определённо да.","Скорее да.","Звёзды молчат.","Спроси позже.","Скорее нет.","Шансы высоки!"]))

@dp.message(Command("choose"))
async def choose(m,c:CommandObject):
    opts=[x.strip() for x in (c.args or "").split("|") if x.strip()]
    await m.reply("🤔 Мой выбор: <b>"+safe(random.choice(opts))+"</b>" if len(opts)>=2 else "Пример: /choose чай | кофе")

@dp.message(Command("truth"))
async def truth(m):await m.reply("💬 Правда: "+random.choice(["Какой у тебя странный талант?","Чего ты боишься?","Какой поступок вспоминаешь со смехом?","Какую песню любишь тайком?"]))

@dp.message(Command("dare"))
async def dare(m):await m.reply("🔥 Действие: "+random.choice(["Напиши следующее сообщение рифмой.","Отправь кому-нибудь комплимент.","Опиши себя тремя эмодзи.","Придумай прозвище чату."]))

@dp.message(Command("quiz"))
async def quiz_cmd(m):
    q,a=random.choice([("Сколько будет 9 × 7?","63"),("Какая планета — Красная?","марс"),("Сколько сторон у шестиугольника?","6"),("Столица Японии?","токио")])
    quiz[m.chat.id]=(a,time.time()+90);await m.reply(f"🧠 {q} Ответь в течение 90 секунд.")

@dp.message(Command("guess"))
async def guess(m,c:CommandObject):
    try:n=int(c.args)
    except (ValueError,TypeError):await m.reply("Укажи число от 1 до 10: /guess 7");return
    secret=random.randint(1,10)
    if n==secret:scores[m.from_user.id]+=1;await m.reply(f"🎉 Угадал! Очки: {scores[m.from_user.id]}")
    else:await m.reply(f"Не угадал — было {secret}.")

@dp.message(Command("ai"))
async def ai_cmd(m,c:CommandObject):
    prompt=(c.args or "").strip()
    if not prompt and m.reply_to_message:prompt=m.reply_to_message.text or m.reply_to_message.caption or ""
    if prompt:await run_ai(m,prompt)
    else:await m.reply("Напиши вопрос после /ai.")

@dp.message(F.new_chat_members)
async def welcome(m):
    if not settings[m.chat.id]["welcome"]:return
    me=await bot.get_me()
    for u in m.new_chat_members:
        if u.id!=me.id:await m.answer(f"👋 Добро пожаловать, {who(u)}!")

@dp.message(F.text)
async def text_features(m):
    if not m.from_user or m.from_user.is_bot:return
    text=m.text.strip();chat=m.chat.id;uid=m.from_user.id
    q=quiz.get(chat)
    if q and time.time()<q[1] and text.lower().strip(" .!?")==q[0]:
        scores[uid]+=1;quiz.pop(chat,None);await m.reply(f"✅ Верно! +1 очко. Всего: {scores[uid]}");return
    if m.chat.type in (ChatType.GROUP,ChatType.SUPERGROUP) and settings[chat]["antispam"] and not await admin(m,uid):
        now=time.monotonic();key=(chat,uid);window=flood[key]
        while window and now-window[0]>FLOOD_SECONDS:window.popleft()
        window.append(now);normalized=re.sub(r"\s+"," ",text.lower()).strip()
        old=last_text.get(key);last_text[key]=(normalized,now)
        if len(window)>FLOOD_LIMIT or (old and old[0]==normalized and now-old[1]<12):
            try:
                await m.delete()
                await bot.restrict_chat_member(chat,uid,permissions=ChatPermissions(can_send_messages=False),until_date=datetime.now(timezone.utc)+timedelta(minutes=1))
                await bot.send_message(chat,f"🛡 {who(m.from_user)}, антиспам ограничил отправку на 1 минуту.")
            except (TelegramBadRequest,TelegramForbiddenError):pass
            return
    low=text.lower()
    if low=="мой факт":await m.reply("🧠 "+random.choice(["У осьминога три сердца.","Банан — ягода с точки зрения ботаники.","У акул хрящевой скелет.","У коал уникальные отпечатки пальцев."]));return
    if low in ("моё животное","мое животное"):await m.reply(random.choice(["🦊 Сегодня ты лиса — стратег.","🐼 Сегодня ты панда — мастер спокойствия.","🦦 Сегодня ты выдра — душа компании.","🦉 Сегодня ты сова — ночной мыслитель."]));return
    if low in ("бобчат","bobchat"):await m.reply("На связи 😎");return
    if low.startswith("бобчат,") and settings[chat]["ai"]:await run_ai(m,text.split(",",1)[1].strip());return
    if m.reply_to_message and m.reply_to_message.from_user and settings[chat]["ai"]:
        me=await bot.get_me()
        if m.reply_to_message.from_user.id==me.id:await run_ai(m,text)

async def main():
    me=await bot.get_me();log.info("Starting as @%s",me.username)
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot,allowed_updates=dp.resolve_used_update_types())

if __name__=="__main__":
    try:asyncio.run(main())
    except (KeyboardInterrupt,SystemExit):log.info("Stopped")
