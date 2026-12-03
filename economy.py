"""Экономика BobChat: работа, машины, дома, бизнесы, банк, казино.

Подключается из bot.py одной строкой: economy.setup(dp, MEMORY_DB, OWNER_IDS)
Кошелёк общий для всех чатов (по id пользователя), хранится в SQLite.
"""
import html
import random
import sqlite3
import threading
import time

CUR = "🪙"
SELL_RATE = 0.7          # при продаже машины или дома возвращается 70 %
DAILY_BASE = 500
DAILY_STEP = 100         # за каждый день серии
DAILY_STREAK_MAX = 10
WORK_COOLDOWN = 30 * 60
ROB_COOLDOWN = 60 * 60
BET_COOLDOWN = 3
PAY_FEE = 0.05
COLLECT_CAP_HOURS = 12   # доход копится не дольше 12 часов
BIZ_MAX_LEVEL = 5
START_CASH = 1000

# key: (название, нужно смен, мин, макс); порядок = сложность заданий
JOBS = {
    "courier": ("Курьер", 0, 80, 140),
    "promo": ("Промоутер", 8, 110, 190),
    "seller": ("Продавец", 15, 150, 250),
    "barista": ("Бариста", 25, 200, 320),
    "driver": ("Водитель", 40, 250, 400),
    "builder": ("Строитель", 60, 350, 550),
    "coder": ("Программист", 100, 500, 800),
    "designer": ("Дизайнер", 140, 650, 1000),
    "doctor": ("Врач", 200, 900, 1400),
    "lawyer": ("Юрист", 280, 1200, 1900),
    "pilot": ("Пилот", 340, 1500, 2300),
    "boss": ("Директор", 400, 2000, 3000),
    "astro": ("Космонавт", 700, 3500, 5000),
}
# key: (название, цена, бонус к зарплате в %)
CARS = {
    "zhiga": ("Жигули", 15_000, 5),
    "vesta": ("Лада Веста", 60_000, 10),
    "camry": ("Toyota Camry", 200_000, 18),
    "m5": ("BMW M5", 700_000, 30),
    "g63": ("Mercedes G63", 2_000_000, 45),
    "lambo": ("Lamborghini", 8_000_000, 70),
}
# key: (название, цена); доход в час = цена * HOUSE_YIELD
HOUSES = {
    "room": ("Комната", 20_000),
    "flat": ("Квартира", 120_000),
    "house": ("Дом", 500_000),
    "cottage": ("Коттедж", 2_000_000),
    "villa": ("Вилла", 10_000_000),
    "castle": ("Замок", 50_000_000),
}
HOUSE_YIELD = 0.012
# key: (название, цена, доход в час на 1 уровне)
BIZ = {
    "kiosk": ("Ларёк", 30_000, 1_200),
    "carwash": ("Автомойка", 70_000, 2_800),
    "cafe": ("Кофейня", 150_000, 6_000),
    "barber": ("Барбершоп", 300_000, 12_000),
    "shop": ("Магазин", 600_000, 24_000),
    "gym": ("Фитнес-клуб", 1_200_000, 48_000),
    "rest": ("Ресторан", 2_500_000, 100_000),
    "hotel": ("Отель", 5_000_000, 200_000),
    "plant": ("Завод", 12_000_000, 480_000),
    "itstudio": ("IT-компания", 25_000_000, 1_000_000),
    "corp": ("Корпорация", 60_000_000, 2_400_000),
    "bank": ("Банк", 150_000_000, 6_000_000),
    "space": ("Космокомпания", 500_000_000, 20_000_000),
}

_lock = threading.RLock()
_conn = None
_cd = {}   # (uid, действие) -> время последнего


def esc(v):
    return html.escape(str(v or ""))


def fmt(n):
    return f"{int(n):,}".replace(",", " ") + f" {CUR}"


def fmt_time(sec):
    sec = int(max(sec, 0))
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    if h:
        return f"{h} ч {m} мин"
    if m:
        return f"{m} мин {s} с"
    return f"{s} с"


def init(path):
    global _conn
    with _lock:
        _conn = sqlite3.connect(path, check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        try:
            _conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.DatabaseError:
            pass
        _conn.executescript("""
        CREATE TABLE IF NOT EXISTS eco_users(
            uid INTEGER PRIMARY KEY, name TEXT, cash INTEGER DEFAULT 0, bank INTEGER DEFAULT 0,
            last_daily REAL DEFAULT 0, streak INTEGER DEFAULT 0, last_work REAL DEFAULT 0,
            job TEXT DEFAULT 'courier', works INTEGER DEFAULT 0, last_rob REAL DEFAULT 0,
            last_collect REAL DEFAULT 0, earned INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS eco_items(
            uid INTEGER, kind TEXT, key TEXT, level INTEGER DEFAULT 1,
            PRIMARY KEY(uid, kind, key));
        """)
        for col in ("title TEXT DEFAULT ''", "titles_seen TEXT DEFAULT ''"):
            try:
                _conn.execute("ALTER TABLE eco_users ADD COLUMN " + col)
            except sqlite3.OperationalError:
                pass
        _conn.commit()


def _cooldown(uid, act, gap):
    now = time.time()
    left = _cd.get((uid, act), 0) + gap - now
    return max(left, 0)


def get_user(uid, name=""):
    with _lock:
        row = _conn.execute("SELECT * FROM eco_users WHERE uid=?", (uid,)).fetchone()
        if row is None:
            _conn.execute("INSERT INTO eco_users(uid,name,cash) VALUES(?,?,?)", (uid, name, START_CASH))
            _conn.commit()
            row = _conn.execute("SELECT * FROM eco_users WHERE uid=?", (uid,)).fetchone()
        elif name and row["name"] != name:
            _conn.execute("UPDATE eco_users SET name=? WHERE uid=?", (name, uid))
            _conn.commit()
        return dict(row)


def _items(uid, kind):
    rows = _conn.execute("SELECT key, level FROM eco_items WHERE uid=? AND kind=?", (uid, kind)).fetchall()
    return {r["key"]: r["level"] for r in rows}


def items(uid, kind):
    with _lock:
        return _items(uid, kind)


def car_bonus(uid):
    owned = items(uid, "car")
    return max([CARS[k][2] for k in owned if k in CARS] or [0])


def biz_income_hour(key, level):
    return int(BIZ[key][2] * (1 + 0.5 * (level - 1)))


def income_per_hour(uid):
    with _lock:
        total = 0
        for k in _items(uid, "house"):
            if k in HOUSES:
                total += int(HOUSES[k][1] * HOUSE_YIELD)
        for k, lv in _items(uid, "biz").items():
            if k in BIZ:
                total += biz_income_hour(k, lv)
        return total


def biz_upgrade_cost(key, level):
    return int(BIZ[key][1] * 0.6 * level)


def biz_invested(key, level):
    return BIZ[key][1] + sum(biz_upgrade_cost(key, l) for l in range(1, level))


def _pending(uid, u=None):
    u = u or dict(_conn.execute("SELECT * FROM eco_users WHERE uid=?", (uid,)).fetchone())
    if not u["last_collect"]:
        return 0, 0
    hours = min((time.time() - u["last_collect"]) / 3600, COLLECT_CAP_HOURS)
    return int(income_per_hour(uid) * hours), hours


def _settle(uid):
    """Начислить накопленный доход на руки и обнулить счётчик (внутри блокировки)."""
    amount, _ = _pending(uid)
    _conn.execute("UPDATE eco_users SET cash=cash+?, earned=earned+?, last_collect=? WHERE uid=?",
                  (amount, amount, time.time(), uid))
    return amount


def collect(uid):
    with _lock:
        get_user(uid)
        if income_per_hour(uid) <= 0:
            return False, "У тебя нет домов и бизнеса, поэтому собирать нечего. Загляни в /shop."
        left_amount, hours = _pending(uid)
        if left_amount <= 0:
            return False, "Пока ничего не накопилось. Загляни чуть позже."
        _settle(uid)
        _conn.commit()
        capped = " (достигнут лимит накопления)" if hours >= COLLECT_CAP_HOURS else ""
        text = f"💼 Собран доход: <b>{fmt(left_amount)}</b>{capped}\nДоход в час: {fmt(income_per_hour(uid))}"
        if random.random() < EVENT_CHANCE_COLLECT:
            ev = random_event(uid, max(left_amount // 4, 300))
            if ev:
                text += "\n\n" + ev
        return True, _with_titles(uid, text)


def daily(uid, name):
    with _lock:
        u = get_user(uid, name)
        now = time.time()
        gap = now - u["last_daily"]
        if gap < 20 * 3600:
            return False, f"Ежедневная награда уже получена. Следующая через {fmt_time(20 * 3600 - gap)}."
        streak = u["streak"] + 1 if gap < 48 * 3600 else 1
        streak = min(streak, DAILY_STREAK_MAX)
        reward = DAILY_BASE + DAILY_STEP * (streak - 1)
        _conn.execute("UPDATE eco_users SET cash=cash+?, earned=earned+?, last_daily=?, streak=? WHERE uid=?",
                      (reward, reward, now, streak, uid))
        _conn.commit()
        return True, _with_titles(uid, f"🎁 Ежедневная награда: <b>{fmt(reward)}</b>\nСерия: {streak} дн. (чем длиннее серия, тем больше награда)")


_tasks = {}   # uid -> активное задание смены
TASK_TIME = 90
FAST_TIME = 12

EVENT_CHANCE_WORK = 0.15
EVENT_CHANCE_COLLECT = 0.10


def _make_task(tier):
    kind = random.choice(["math", "odd", "seq"])
    if kind == "math":
        if tier < 4:
            a, b = random.randint(10, 60), random.randint(10, 60)
            q, ans = f"{a} + {b}", a + b
        elif tier < 8:
            a, b = random.randint(6, 19), random.randint(6, 19)
            q, ans = f"{a} × {b}", a * b
        else:
            a, b, c = random.randint(12, 29), random.randint(6, 19), random.randint(20, 99)
            q, ans = f"{a} × {b} + {c}", a * b + c
        opts = {ans}
        while len(opts) < 3:
            opts.add(ans + random.choice([-10, -2, -1, 1, 2, 10, 11, -11]))
        opts = list(opts)
        random.shuffle(opts)
        return "Посчитай в уме: <b>" + q + "</b>", [str(o) for o in opts], opts.index(ans)
    if kind == "odd":
        pairs = [("🍎", "🍏"), ("🔵", "🟣"), ("🐶", "🐱"), ("⭐", "🌟"), ("🚗", "🚕"), ("🌲", "🌴"), ("😀", "😃")]
        base, odd = random.choice(pairs)
        n = 4 if tier < 6 else 5
        idx = random.randrange(n)
        opts = [odd if i == idx else base for i in range(n)]
        return "Найди лишний значок, нажми на него:", opts, idx
    start, step = random.randint(1, 9), random.randint(2, 9)
    if tier >= 6:
        seq = [start * (2 ** i) for i in range(4)]
        ans = start * 16
    else:
        seq = [start + step * i for i in range(4)]
        ans = start + step * 4
    opts = {ans}
    while len(opts) < 3:
        opts.add(ans + random.choice([-3, -2, -1, 1, 2, 3, 5]))
    opts = list(opts)
    random.shuffle(opts)
    return "Продолжи ряд: <b>" + ", ".join(map(str, seq)) + ", ?</b>", [str(o) for o in opts], opts.index(ans)


def work_start(uid, name):
    """Начать смену: возвращает (ok, текст, варианты кнопок или None)."""
    with _lock:
        u = get_user(uid, name)
        left = u["last_work"] + WORK_COOLDOWN - time.time()
        if left > 0:
            return False, f"Ты ещё отдыхаешь после смены. Следующая через {fmt_time(left)}.", None
        key = u["job"] if u["job"] in JOBS else "courier"
        tier = list(JOBS).index(key)
        text, opts, ans = _make_task(tier)
        _conn.execute("UPDATE eco_users SET last_work=? WHERE uid=?", (time.time(), uid))
        _conn.commit()
        _tasks[uid] = {"ans": ans, "t": time.time(), "job": key}
        return True, (f"💼 <b>Смена: {JOBS[key][0]}</b>\n{text}\n\n"
                      f"Ответь за {FAST_TIME} с, чтобы получить премию. Время на смену: {TASK_TIME} с."), opts


def work_answer(uid, idx):
    with _lock:
        task = _tasks.pop(uid, None)
        if task is None:
            return False, "Эта смена уже закончена. Начни новую: /work"
        u = get_user(uid)
        job = JOBS[task["job"]]
        elapsed = time.time() - task["t"]
        base = random.randint(job[2], job[3])
        bonus = car_bonus(uid)
        if elapsed > TASK_TIME:
            pay_, note = int(base * 0.25), "⌛ Ты не успел, смена зачтена частично."
        elif idx != task["ans"]:
            pay_, note = int(base * 0.4), "❌ Ошибка в задании, оплата 40%."
        elif elapsed <= FAST_TIME:
            pay_, note = int(base * 1.3), "⚡ Быстро и без ошибок: премия +30%."
        else:
            pay_, note = base, "✅ Задание выполнено."
        pay_ = int(pay_ * (1 + bonus / 100))
        _conn.execute("UPDATE eco_users SET cash=cash+?, earned=earned+?, works=works+1 WHERE uid=?",
                      (pay_, pay_, uid))
        _conn.commit()
        text = f"{note}\nПрофессия: {job[0]}. Заработано: <b>{fmt(pay_)}</b>"
        if bonus:
            text += f" (бонус машины +{bonus}%)"
        nxt = [v for v in JOBS.values() if v[1] > u["works"] + 1]
        if nxt:
            text += f"\nДо профессии «{nxt[0][0]}»: {nxt[0][1] - u['works'] - 1} смен."
        if random.random() < EVENT_CHANCE_WORK:
            ev = random_event(uid, pay_)
            if ev:
                text += "\n\n" + ev
        return True, _with_titles(uid, text)


def random_event(uid, ref=300):
    """Случайное событие жизни (внутри блокировки). Возвращает текст или None."""
    u = dict(_conn.execute("SELECT * FROM eco_users WHERE uid=?", (uid,)).fetchone())
    cars, houses, biz = _items(uid, "car"), _items(uid, "house"), _items(uid, "biz")
    pool = ["wallet", "bonus", "viral", "tax"]
    if cars:
        pool.append("repair")
    if houses:
        pool.append("leak")
    if biz:
        pool += ["audit", "boom"]
    ev = random.choice(pool)
    ref = max(ref, 200)

    def take(amount):
        amount = int(min(amount, u["cash"]))
        _conn.execute("UPDATE eco_users SET cash=cash-? WHERE uid=?", (amount, uid))
        return amount

    def give(amount):
        _conn.execute("UPDATE eco_users SET cash=cash+?, earned=earned+? WHERE uid=?", (amount, amount, uid))
        return amount

    if ev == "wallet":
        return f"🎉 Событие: ты нашёл на улице кошелёк. Внутри {fmt(give(ref * random.randint(2, 5)))}."
    if ev == "bonus":
        return f"🎉 Событие: начальство выписало премию {fmt(give(ref * random.randint(1, 3)))}."
    if ev == "viral":
        return f"🎉 Событие: твоё видео завирусилось, рекламодатели заплатили {fmt(give(ref * random.randint(3, 6)))}."
    if ev == "tax":
        amount = take(min(u["cash"] * 0.04, 200_000))
        return f"📄 Событие: налоговая проверка, списано {fmt(amount)}." if amount else None
    if ev == "repair":
        k = max(cars, key=lambda x: CARS[x][1])
        return f"🔧 Событие: поломка, ремонт {CARS[k][0]} обошёлся в {fmt(take(CARS[k][1] * 0.02))}."
    if ev == "leak":
        k = random.choice(list(houses))
        return f"🚿 Событие: в доме «{HOUSES[k][0]}» прорвало трубу, ремонт {fmt(take(HOUSES[k][1] * 0.015))}."
    if ev == "audit":
        k = random.choice(list(biz))
        return f"🧾 Событие: проверка в бизнесе «{BIZ[k][0]}», штраф {fmt(take(biz_invested(k, biz[k]) * 0.03))}."
    if ev == "boom":
        gain = income_per_hour(uid) * 3
        return f"📈 Событие: резкий всплеск спроса, бизнес принёс ещё {fmt(give(gain))}."
    return None


# --------------------------------------------------------------- титулы
# key: (название, описание, условие по статистике)
TITLES = {
    "rookie": ("Новичок", "стартовый титул", lambda s: True),
    "worker": ("Работяга", "50 смен", lambda s: s["works"] >= 50),
    "workaholic": ("Трудоголик", "300 смен", lambda s: s["works"] >= 300),
    "legend": ("Легенда труда", "1000 смен", lambda s: s["works"] >= 1000),
    "driver": ("Автовладелец", "купить машину", lambda s: s["cars"] >= 1),
    "collector": ("Автоколлекционер", "4 машины", lambda s: s["cars"] >= 4),
    "racer": ("Гонщик", "купить Lamborghini", lambda s: s["lambo"]),
    "landlord": ("Домовладелец", "3 дома", lambda s: s["houses"] >= 3),
    "king": ("Король замка", "купить замок", lambda s: s["castle"]),
    "founder": ("Предприниматель", "открыть бизнес", lambda s: s["biz"] >= 1),
    "tycoon": ("Магнат", "5 бизнесов", lambda s: s["biz"] >= 5),
    "empire": ("Империя", "8 бизнесов", lambda s: s["biz"] >= 8),
    "maxed": ("Перфекционист", "бизнес 5 уровня", lambda s: s["maxbiz"]),
    "loyal": ("Верный", "серия наград 10 дней", lambda s: s["streak"] >= 10),
    "rentier": ("Рантье", "доход 100 000 в час", lambda s: s["income"] >= 100_000),
    "millionaire": ("Миллионер", "капитал 1 000 000", lambda s: s["nw"] >= 1_000_000),
    "multi": ("Мультимиллионер", "капитал 10 000 000", lambda s: s["nw"] >= 10_000_000),
    "billionaire": ("Миллиардер", "капитал 1 000 000 000", lambda s: s["nw"] >= 1_000_000_000),
}


def _stats(uid):
    u = dict(_conn.execute("SELECT * FROM eco_users WHERE uid=?", (uid,)).fetchone())
    cars, houses, biz = _items(uid, "car"), _items(uid, "house"), _items(uid, "biz")
    return {
        "works": u["works"], "streak": u["streak"], "cars": len(cars), "houses": len(houses),
        "biz": len(biz), "lambo": "lambo" in cars, "castle": "castle" in houses,
        "maxbiz": any(lv >= BIZ_MAX_LEVEL for lv in biz.values()),
        "income": income_per_hour(uid),
        "nw": u["cash"] + u["bank"] + assets_value(uid),
    }


def unlocked_titles(uid):
    with _lock:
        s = _stats(uid)
        return [k for k, (_, _, cond) in TITLES.items() if cond(s)]


def _with_titles(uid, text):
    """Добавить в текст сообщение о новых титулах (внутри блокировки)."""
    row = _conn.execute("SELECT titles_seen FROM eco_users WHERE uid=?", (uid,)).fetchone()
    seen = set(filter(None, (row["titles_seen"] or "").split(",")))
    now = set(unlocked_titles(uid))
    new = [k for k in TITLES if k in now and k not in seen]
    if not new:
        return text
    if not seen:                       # первая проверка: не засыпаем стартовыми
        new_show = [k for k in new if k != "rookie"]
    else:
        new_show = new
    _conn.execute("UPDATE eco_users SET titles_seen=? WHERE uid=?", (",".join(sorted(now)), uid))
    _conn.commit()
    if new_show:
        text += "\n\n🏅 Новый титул: " + ", ".join(f"<b>{TITLES[k][0]}</b>" for k in new_show) + " (/titles)"
    return text


def set_title(uid, key):
    with _lock:
        get_user(uid)
        if key not in TITLES or key not in unlocked_titles(uid):
            return False, "Этот титул ещё не открыт."
        _conn.execute("UPDATE eco_users SET title=? WHERE uid=?", (key, uid))
        _conn.commit()
        return True, f"Теперь у тебя титул «{TITLES[key][0]}»."


def title_of(uid):
    with _lock:
        row = _conn.execute("SELECT title FROM eco_users WHERE uid=?", (uid,)).fetchone()
        k = row["title"] if row else ""
        if k in TITLES and k in unlocked_titles(uid):
            return TITLES[k][0]
        best = [t for t in unlocked_titles(uid) if t != "rookie"]
        return TITLES[best[-1]][0] if best else TITLES["rookie"][0]


def set_job(uid, key):
    with _lock:
        u = get_user(uid)
        if key not in JOBS:
            return False, "Такой профессии нет."
        if u["works"] < JOBS[key][1]:
            return False, f"Нужно отработать {JOBS[key][1]} смен, у тебя {u['works']}."
        _conn.execute("UPDATE eco_users SET job=? WHERE uid=?", (key, uid))
        _conn.commit()
        return True, f"Теперь ты работаешь: {JOBS[key][0]}."


def buy(uid, kind, key):
    with _lock:
        u = get_user(uid)
        table = {"car": CARS, "house": HOUSES, "biz": BIZ}.get(kind)
        if table is None or key not in table:
            return False, "Такого товара нет."
        price = table[key][1]
        owned = _items(uid, kind)
        if kind == "biz" and key in owned:
            lv = owned[key]
            if lv >= BIZ_MAX_LEVEL:
                return False, "Бизнес уже улучшен до максимума."
            cost = biz_upgrade_cost(key, lv)
            if u["cash"] < cost:
                return False, f"Не хватает {fmt(cost - u['cash'])}."
            _settle(uid)
            _conn.execute("UPDATE eco_users SET cash=cash-? WHERE uid=?", (cost, uid))
            _conn.execute("UPDATE eco_items SET level=level+1 WHERE uid=? AND kind='biz' AND key=?", (uid, key))
            _conn.commit()
            return True, _with_titles(uid, f"⬆️ {BIZ[key][0]}: уровень {lv + 1}. Доход: {fmt(biz_income_hour(key, lv + 1))} в час.")
        if key in owned:
            return False, "Это у тебя уже есть."
        if u["cash"] < price:
            return False, f"Не хватает {fmt(price - u['cash'])}."
        if kind in ("house", "biz"):
            _settle(uid)
        _conn.execute("UPDATE eco_users SET cash=cash-? WHERE uid=?", (price, uid))
        _conn.execute("INSERT INTO eco_items(uid,kind,key,level) VALUES(?,?,?,1)", (uid, kind, key))
        if kind in ("house", "biz"):
            _conn.execute("UPDATE eco_users SET last_collect=? WHERE uid=?", (time.time(), uid))
        _conn.commit()
        return True, _with_titles(uid, f"✅ Куплено: {table[key][0]} за {fmt(price)}.")


def sell(uid, kind, key):
    with _lock:
        get_user(uid)
        table = {"car": CARS, "house": HOUSES}.get(kind)
        if table is None or key not in _items(uid, kind):
            return False, "Этого нет в твоём имуществе."
        if kind == "house":
            _settle(uid)
        value = int(table[key][1] * SELL_RATE)
        _conn.execute("DELETE FROM eco_items WHERE uid=? AND kind=? AND key=?", (uid, kind, key))
        _conn.execute("UPDATE eco_users SET cash=cash+? WHERE uid=?", (value, uid))
        _conn.commit()
        return True, f"Продано: {table[key][0]} за {fmt(value)}."


def bank_move(uid, direction, amount_text):
    with _lock:
        u = get_user(uid)
        src, dst = ("cash", "bank") if direction == "dep" else ("bank", "cash")
        have = u[src]
        amount = parse_amount(amount_text, have)
        if amount is None or amount <= 0:
            return False, "Укажи сумму числом или слово «все»."
        if amount > have:
            return False, f"Недостаточно средств. Доступно: {fmt(have)}."
        _conn.execute(f"UPDATE eco_users SET {src}={src}-?, {dst}={dst}+? WHERE uid=?", (amount, amount, uid))
        _conn.commit()
        word = "положено в банк" if direction == "dep" else "снято со счёта"
        return True, f"Банк: {word} {fmt(amount)}. Банк — защита от ограблений."


def parse_amount(text, have):
    t = (text or "").strip().lower().replace(" ", "").replace("_", "")
    if not t:
        return None
    if t in ("все", "всё", "all", "max"):
        return have
    if t.endswith("%") and t[:-1].isdigit():
        return have * min(int(t[:-1]), 100) // 100
    mult = 1
    if t.endswith("к") or t.endswith("k"):
        mult, t = 1_000, t[:-1]
    elif t.endswith("м") or t.endswith("m"):
        mult, t = 1_000_000, t[:-1]
    if not t.isdigit():
        return None
    return int(t) * mult


def pay(uid, name, to_uid, to_name, amount_text):
    with _lock:
        u = get_user(uid, name)
        get_user(to_uid, to_name)
        if uid == to_uid:
            return False, "Самому себе переводить бессмысленно."
        amount = parse_amount(amount_text, u["cash"])
        if amount is None or amount < 10:
            return False, "Минимальный перевод — 10. Пример: /pay 500 (ответом на сообщение)."
        if amount > u["cash"]:
            return False, f"Не хватает наличных. У тебя {fmt(u['cash'])}."
        fee = int(amount * PAY_FEE)
        _conn.execute("UPDATE eco_users SET cash=cash-? WHERE uid=?", (amount, uid))
        _conn.execute("UPDATE eco_users SET cash=cash+? WHERE uid=?", (amount - fee, to_uid))
        _conn.commit()
        return True, f"Перевод выполнен: {fmt(amount - fee)} (комиссия {fmt(fee)})."


def rob(uid, name, victim_uid, victim_name):
    with _lock:
        u = get_user(uid, name)
        v = get_user(victim_uid, victim_name)
        if uid == victim_uid:
            return False, "Себя грабить не получится."
        left = u["last_rob"] + ROB_COOLDOWN - time.time()
        if left > 0:
            return False, f"Полиция ещё рядом. Повтори через {fmt_time(left)}."
        if u["cash"] < 300:
            return False, "Для вылазки нужно хотя бы 300 наличными: на штраф."
        if v["cash"] < 500:
            return False, "У цели меньше 500 наличными, не стоит рисковать. Деньги в банке защищены."
        _conn.execute("UPDATE eco_users SET last_rob=? WHERE uid=?", (time.time(), uid))
        if random.random() < 0.4:
            loot = int(v["cash"] * random.uniform(0.1, 0.3))
            _conn.execute("UPDATE eco_users SET cash=cash-? WHERE uid=?", (loot, victim_uid))
            _conn.execute("UPDATE eco_users SET cash=cash+? WHERE uid=?", (loot, uid))
            _conn.commit()
            return True, f"🥷 Ограбление удалось: украдено {fmt(loot)}."
        fine = min(u["cash"], 300 + int(u["cash"] * 0.05))
        _conn.execute("UPDATE eco_users SET cash=cash-? WHERE uid=?", (fine, uid))
        _conn.execute("UPDATE eco_users SET cash=cash+? WHERE uid=?", (fine, victim_uid))
        _conn.commit()
        return False, f"🚓 Тебя поймали. Штраф {fmt(fine)} отправлен пострадавшему."


def bet(uid, name, amount_text):
    with _lock:
        u = get_user(uid, name)
        if _cooldown(uid, "bet", BET_COOLDOWN) > 0:
            return False, "Не так быстро, подожди пару секунд."
        amount = parse_amount(amount_text, u["cash"])
        if amount is None or amount < 10:
            return False, "Минимальная ставка — 10. Пример: /bet 500 или /bet все"
        if amount > u["cash"]:
            return False, f"Не хватает наличных. У тебя {fmt(u['cash'])}."
        _cd[(uid, "bet")] = time.time()
        if random.random() < 0.47:
            _conn.execute("UPDATE eco_users SET cash=cash+? WHERE uid=?", (amount, uid))
            _conn.commit()
            return True, f"🎲 Выигрыш! +{fmt(amount)}"
        _conn.execute("UPDATE eco_users SET cash=cash-? WHERE uid=?", (amount, uid))
        _conn.commit()
        return False, f"🎲 Проигрыш. −{fmt(amount)}"


SLOT_SYMBOLS = ["🍒", "🍋", "🔔", "💎", "7️⃣"]


def slots(uid, name, amount_text):
    with _lock:
        u = get_user(uid, name)
        if _cooldown(uid, "bet", BET_COOLDOWN) > 0:
            return False, "Не так быстро, подожди пару секунд."
        amount = parse_amount(amount_text, u["cash"])
        if amount is None or amount < 10:
            return False, "Минимальная ставка — 10. Пример: /slots 500"
        if amount > u["cash"]:
            return False, f"Не хватает наличных. У тебя {fmt(u['cash'])}."
        _cd[(uid, "bet")] = time.time()
        r = [random.choice(SLOT_SYMBOLS) for _ in range(3)]
        distinct = len(set(r))
        mult = 8 if distinct == 1 else 1.3 if distinct == 2 else 0
        prize = int(amount * mult)
        delta = prize - amount
        _conn.execute("UPDATE eco_users SET cash=cash+? WHERE uid=?", (delta, uid))
        _conn.commit()
        line = " ".join(r)
        if mult == 0:
            return False, f"🎰 {line}\nНе повезло: −{fmt(amount)}"
        if mult == 8:
            return True, f"🎰 {line}\nДжекпот! Выплата {fmt(prize)} (×8)"
        return True, f"🎰 {line}\nПара: выплата {fmt(prize)} (×1.3)"


def assets_value(uid):
    cars = sum(int(CARS[k][1] * SELL_RATE) for k in _items(uid, "car") if k in CARS)
    houses = sum(int(HOUSES[k][1] * SELL_RATE) for k in _items(uid, "house") if k in HOUSES)
    biz = sum(int(biz_invested(k, lv) * SELL_RATE) for k, lv in _items(uid, "biz").items() if k in BIZ)
    return cars + houses + biz


def net_worth(uid):
    with _lock:
        u = get_user(uid)
        return u["cash"] + u["bank"] + assets_value(uid)


def top(limit=10):
    with _lock:
        rows = _conn.execute("SELECT uid, name FROM eco_users").fetchall()
        data = [(net_worth(r["uid"]), (r["name"] or str(r["uid"])) + " · " + title_of(r["uid"])) for r in rows]
    data.sort(reverse=True)
    return data[:limit]


def profile_text(uid, name):
    with _lock:
        u = get_user(uid, name)
        cars = items(uid, "car")
        houses = items(uid, "house")
        biz = items(uid, "biz")
        pending, _ = _pending(uid, u)
        job = JOBS.get(u["job"], JOBS["courier"])
        lines = [
            f"💰 <b>{esc(name)}</b> · {title_of(uid)}",
            f"Наличные: {fmt(u['cash'])}",
            f"Банк: {fmt(u['bank'])}",
            f"Чистый капитал: {fmt(u['cash'] + u['bank'] + assets_value(uid))}",
            f"Работа: {job[0]} (смен: {u['works']})",
            f"Серия наград: {u['streak']} дн.",
        ]
        if cars:
            lines.append("🚗 Машины: " + ", ".join(CARS[k][0] for k in cars if k in CARS))
        if houses:
            lines.append("🏠 Жильё: " + ", ".join(HOUSES[k][0] for k in houses if k in HOUSES))
        if biz:
            lines.append("🏢 Бизнес: " + ", ".join(f"{BIZ[k][0]} ур.{lv}" for k, lv in biz.items() if k in BIZ))
        inc = income_per_hour(uid)
        if inc:
            lines.append(f"Доход в час: {fmt(inc)}; накоплено: {fmt(pending)} (/collect)")
        return "\n".join(lines)


# ---------------------------------------------------------------- Telegram

def setup(dp, db_path, owner_ids=()):
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.filters import Command, CommandObject
    from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

    init(db_path)

    def who(m):
        u = m.from_user
        return u.id, (" ".join(x for x in (u.first_name, u.last_name) if x) or "Участник")

    def kb(rows):
        return InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=t, callback_data=d) for t, d in row] for row in rows])

    def hub(uid):
        return ("🏪 <b>Магазин и город</b>\nВыбери раздел:", kb([
            [("💼 Работа", f"eco:jobs:{uid}"), ("🚗 Машины", f"eco:cars:{uid}")],
            [("🏠 Дома", f"eco:houses:{uid}"), ("🏢 Бизнес", f"eco:biz:{uid}")],
            [("🎒 Имущество", f"eco:inv:{uid}"), ("🏅 Титулы", f"eco:titles:{uid}")],
        ]))

    def view(uid, section):
        u = get_user(uid)
        back = [("◀️ Назад", f"eco:hub:{uid}")]
        head = f"Наличные: {fmt(u['cash'])}\n\n"
        if section == "jobs":
            lines, rows = [], []
            for k, (n, need, lo, hi) in JOBS.items():
                ok = u["works"] >= need
                mark = "✅ " if u["job"] == k else ("" if ok else "🔒 ")
                lines.append(f"{mark}<b>{n}</b>: {lo}–{hi} за смену; нужно смен: {need}")
                rows.append([(f"{mark}{n}", f"eco:job:{uid}:{k}")])
            text = f"💼 <b>Работа</b>\n{head}Смен отработано: {u['works']}. Команда /work (раз в 30 минут).\n\n" + "\n".join(lines)
            return text, kb(rows + [back])
        if section == "cars":
            owned = items(uid, "car")
            lines, rows = [], []
            for k, (n, price, b) in CARS.items():
                mark = "✅ " if k in owned else ""
                lines.append(f"{mark}<b>{n}</b>: {fmt(price)}; зарплата +{b}%")
                if k not in owned:
                    rows.append([(f"{n} — {fmt(price)}", f"eco:buy:{uid}:car:{k}")])
            text = f"🚗 <b>Автосалон</b>\n{head}Действует бонус лучшей машины.\n\n" + "\n".join(lines)
            return text, kb(rows + [back])
        if section == "houses":
            owned = items(uid, "house")
            lines, rows = [], []
            for k, (n, price) in HOUSES.items():
                mark = "✅ " if k in owned else ""
                lines.append(f"{mark}<b>{n}</b>: {fmt(price)}; аренда {fmt(int(price * HOUSE_YIELD))} в час")
                if k not in owned:
                    rows.append([(f"{n} — {fmt(price)}", f"eco:buy:{uid}:house:{k}")])
            text = f"🏠 <b>Недвижимость</b>\n{head}Дома приносят доход, его забирают командой /collect.\n\n" + "\n".join(lines)
            return text, kb(rows + [back])
        if section == "biz":
            owned = items(uid, "biz")
            lines, rows = [], []
            for k, (n, price, inc) in BIZ.items():
                if k in owned:
                    lv = owned[k]
                    lines.append(f"✅ <b>{n}</b> ур.{lv}: {fmt(biz_income_hour(k, lv))} в час")
                    if lv < BIZ_MAX_LEVEL:
                        rows.append([(f"⬆️ {n} → ур.{lv + 1} — {fmt(biz_upgrade_cost(k, lv))}", f"eco:buy:{uid}:biz:{k}")])
                else:
                    lines.append(f"<b>{n}</b>: {fmt(price)}; {fmt(inc)} в час")
                    rows.append([(f"{n} — {fmt(price)}", f"eco:buy:{uid}:biz:{k}")])
            text = (f"🏢 <b>Бизнес</b>\n{head}Прибыль копится до {COLLECT_CAP_HOURS} часов, "
                    f"забирай её командой /collect. Каждый уровень даёт +50% дохода.\n\n" + "\n".join(lines))
            return text, kb(rows + [back])
        if section == "titles":
            got = unlocked_titles(uid)
            cur = title_of(uid)
            lines, rows = [], []
            for k, (n, desc, _) in TITLES.items():
                if k in got:
                    lines.append(f"{'⭐' if n == cur else '✅'} <b>{n}</b>: {desc}")
                    rows.append([(("⭐ " if n == cur else "") + n, f"eco:title:{uid}:{k}")])
                else:
                    lines.append(f"🔒 {n}: {desc}")
            return (f"🏅 <b>Титулы</b>\nОткрыто: {len(got)} из {len(TITLES)}. Нажми на открытый титул, чтобы надеть его "
                    "(он виден в профиле и в /rich).\n\n" + "\n".join(lines)), kb(rows + [back])
        if section == "inv":
            rows = []
            for k in items(uid, "car"):
                if k in CARS:
                    rows.append([(f"Продать {CARS[k][0]} за {fmt(CARS[k][1] * SELL_RATE)}", f"eco:sell:{uid}:car:{k}")])
            for k in items(uid, "house"):
                if k in HOUSES:
                    rows.append([(f"Продать {HOUSES[k][0]} за {fmt(HOUSES[k][1] * SELL_RATE)}", f"eco:sell:{uid}:house:{k}")])
            return profile_text(uid, "Твоё имущество") + "\n\nПри продаже возвращается 70% цены.", kb(rows + [back])
        return hub(uid)

    async def edit(call, text, markup):
        try:
            await call.message.edit_text(text, reply_markup=markup)
        except TelegramBadRequest:
            pass

    @dp.message(Command("balance", "bal", "wallet", "eco"))
    async def balance_cmd(message: Message):
        if not message.from_user:
            return
        target = message.reply_to_message.from_user if message.reply_to_message and message.reply_to_message.from_user else message.from_user
        if target.is_bot:
            await message.reply("У ботов нет кошелька.")
            return
        uid = target.id
        name = " ".join(x for x in (target.first_name, target.last_name) if x) or "Участник"
        await message.reply(profile_text(uid, name) + "\n\nМагазин: /shop · Работа: /work · Награда: /daily")

    @dp.message(Command("daily"))
    async def daily_cmd(message: Message):
        if not message.from_user:
            return
        uid, name = who(message)
        await message.reply(daily(uid, name)[1])

    @dp.message(Command("work"))
    async def work_cmd(message: Message):
        if not message.from_user:
            return
        uid, name = who(message)
        ok, text, opts = work_start(uid, name)
        if not ok:
            await message.reply(text)
            return
        await message.reply(text, reply_markup=kb([[(o, f"eco:wk:{uid}:{i}") for i, o in enumerate(opts)]]))

    @dp.message(Command("titles", "title"))
    async def titles_cmd(message: Message):
        if not message.from_user:
            return
        uid, name = who(message)
        get_user(uid, name)
        text, markup = view(uid, "titles")
        await message.reply(text, reply_markup=markup)

    @dp.message(Command("jobs", "job"))
    async def jobs_cmd(message: Message):
        if not message.from_user:
            return
        uid, _ = who(message)
        text, markup = view(uid, "jobs")
        await message.reply(text, reply_markup=markup)

    @dp.message(Command("shop", "market", "store"))
    async def shop_cmd(message: Message):
        if not message.from_user:
            return
        uid, _ = who(message)
        text, markup = hub(uid)
        await message.reply(text, reply_markup=markup)

    @dp.message(Command("inv", "inventory", "assets"))
    async def inv_cmd(message: Message):
        if not message.from_user:
            return
        uid, _ = who(message)
        text, markup = view(uid, "inv")
        await message.reply(text, reply_markup=markup)

    @dp.message(Command("collect", "income"))
    async def collect_cmd(message: Message):
        if not message.from_user:
            return
        uid, name = who(message)
        get_user(uid, name)
        await message.reply(collect(uid)[1])

    @dp.message(Command("dep", "deposit"))
    async def dep_cmd(message: Message, command: CommandObject):
        if not message.from_user:
            return
        uid, name = who(message)
        get_user(uid, name)
        await message.reply(bank_move(uid, "dep", command.args)[1])

    @dp.message(Command("withdraw", "wd"))
    async def wd_cmd(message: Message, command: CommandObject):
        if not message.from_user:
            return
        uid, name = who(message)
        get_user(uid, name)
        await message.reply(bank_move(uid, "wd", command.args)[1])

    @dp.message(Command("pay", "give"))
    async def pay_cmd(message: Message, command: CommandObject):
        if not message.from_user:
            return
        target = message.reply_to_message.from_user if message.reply_to_message else None
        if not target or target.is_bot:
            await message.reply("Ответь командой на сообщение человека: /pay 500")
            return
        uid, name = who(message)
        tname = " ".join(x for x in (target.first_name, target.last_name) if x) or "Участник"
        await message.reply(pay(uid, name, target.id, tname, command.args)[1])

    @dp.message(Command("rob", "steal"))
    async def rob_cmd(message: Message):
        if not message.from_user:
            return
        target = message.reply_to_message.from_user if message.reply_to_message else None
        if not target or target.is_bot:
            await message.reply("Ответь командой /rob на сообщение того, кого хочешь ограбить.")
            return
        uid, name = who(message)
        tname = " ".join(x for x in (target.first_name, target.last_name) if x) or "Участник"
        await message.reply(rob(uid, name, target.id, tname)[1])

    @dp.message(Command("bet", "gamble"))
    async def bet_cmd(message: Message, command: CommandObject):
        if not message.from_user:
            return
        uid, name = who(message)
        await message.reply(bet(uid, name, command.args)[1])

    @dp.message(Command("slots", "slot"))
    async def slots_cmd(message: Message, command: CommandObject):
        if not message.from_user:
            return
        uid, name = who(message)
        await message.reply(slots(uid, name, command.args)[1])

    @dp.message(Command("rich", "ecotop", "richest"))
    async def rich_cmd(message: Message):
        rows = top(10)
        if not rows:
            await message.reply("Пока никто не играет в экономику. Начни с /daily.")
            return
        medals = ["🥇", "🥈", "🥉"]
        lines = [f"{medals[i] if i < 3 else str(i + 1) + '.'} {esc(n)} — {fmt(w)}" for i, (w, n) in enumerate(rows)]
        await message.reply("🏆 <b>Самые богатые</b> (наличные + банк + имущество)\n" + "\n".join(lines))

    @dp.message(Command("ecoadd"))
    async def ecoadd_cmd(message: Message, command: CommandObject):
        """Выдача монет создателем: /ecoadd 1000 ответом на сообщение."""
        if not message.from_user or message.from_user.id not in owner_ids:
            return
        target = message.reply_to_message.from_user if message.reply_to_message else message.from_user
        try:
            amount = int((command.args or "").split()[0])
        except (ValueError, IndexError):
            await message.reply("Пример: /ecoadd 1000 (ответом на сообщение)")
            return
        with _lock:
            get_user(target.id, target.first_name or "")
            _conn.execute("UPDATE eco_users SET cash=MAX(cash+?,0) WHERE uid=?", (amount, target.id))
            _conn.commit()
        await message.reply(f"Готово: {amount:+d} {CUR} для {esc(target.first_name)}.")

    @dp.callback_query(lambda c: (c.data or "").startswith("eco:"))
    async def eco_cb(call: CallbackQuery):
        parts = (call.data or "").split(":")
        try:
            uid = int(parts[2])
        except (IndexError, ValueError):
            await call.answer()
            return
        if call.from_user.id != uid:
            await call.answer("Это меню другого игрока. Открой своё: /shop", show_alert=True)
            return
        act = parts[1]
        get_user(uid, call.from_user.first_name or "")
        if act == "hub":
            text, markup = hub(uid)
            await edit(call, text, markup)
        elif act == "wk" and len(parts) > 3:
            ok, msg = work_answer(uid, int(parts[3]) if parts[3].isdigit() else -1)
            try:
                await call.message.edit_text(msg, reply_markup=None)
            except TelegramBadRequest:
                pass
            await call.answer()
            return
        elif act == "title" and len(parts) > 3:
            ok, msg = set_title(uid, parts[3])
            await call.answer(msg, show_alert=not ok)
            text, markup = view(uid, "titles")
            await edit(call, text, markup)
            return
        elif act in ("jobs", "cars", "houses", "biz", "inv", "titles"):
            text, markup = view(uid, act)
            await edit(call, text, markup)
        elif act == "job" and len(parts) > 3:
            ok, msg = set_job(uid, parts[3])
            await call.answer(msg, show_alert=not ok)
            text, markup = view(uid, "jobs")
            await edit(call, text, markup)
            return
        elif act == "buy" and len(parts) > 4:
            ok, msg = buy(uid, parts[3], parts[4])
            await call.answer(msg, show_alert=True)
            section = {"car": "cars", "house": "houses", "biz": "biz"}[parts[3]] if parts[3] in ("car", "house", "biz") else "hub"
            text, markup = view(uid, section)
            await edit(call, text, markup)
            return
        elif act == "sell" and len(parts) > 4:
            ok, msg = sell(uid, parts[3], parts[4])
            await call.answer(msg, show_alert=True)
            text, markup = view(uid, "inv")
            await edit(call, text, markup)
            return
        await call.answer()
