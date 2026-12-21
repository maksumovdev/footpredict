import asyncio, gzip, html, json, logging, os
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote

from aiohttp import web, ClientSession, ClientTimeout
from dotenv import load_dotenv
from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter, TelegramBadRequest
from aiogram.filters import Command, CommandStart, CommandObject
from aiogram.types import (BufferedInputFile, CallbackQuery, Message, KeyboardButton,
    InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, ReplyKeyboardMarkup)
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application

import core, db

load_dotenv()

TOKEN = os.environ["BOT_TOKEN"]
ADMIN = int(os.environ["ADMIN_ID"])
PORT = int(os.environ.get("PORT", 10000))
PUBLIC = os.environ.get("RENDER_EXTERNAL_URL", "").rstrip("/")  # bo'sh = kompyuter
BASE = PUBLIC or f"http://localhost:{PORT}"
SECRET = os.environ["WEBHOOK_SECRET"] if PUBLIC else None
API_KEY = os.environ.get("FOOTBALL_KEY")

bot, dp = Bot(TOKEN), Dispatcher()
pool = None
CACHE, CLUBSET, SENT = [], set(), set()   # baza uxlashi uchun xotirada nusxa
draft = {}
OPEN = timedelta(hours=24)  # tahmin shuncha oldin ochiladi

MENU = ReplyKeyboardMarkup(resize_keyboard=True, keyboard=[
    [KeyboardButton(text="⚽ O'yinlar"), KeyboardButton(text="🏆 Reyting")],
    [KeyboardButton(text="👤 Profil"), KeyboardButton(text="🔔 Eslatma")]])

now = lambda: datetime.now(timezone.utc)
when = lambda t: t.astimezone(core.TZ).strftime("%d.%m %H:%M")

async def reload():
    global CACHE
    CACHE = [dict(r) for r in await pool.fetch(
        "SELECT * FROM matches WHERE kickoff>now()-interval '10 days'")]
    CLUBSET.clear()
    CLUBSET.update(r["name"] for r in await pool.fetch("SELECT name FROM clubs"))

def days():
    return core.select(CACHE, CLUBSET)

async def settle(mid):
    """Ballarni qayta hisoblaydi (tuzatishda ham ishlaydi)."""
    m = await pool.fetchrow("SELECT * FROM matches WHERE id=$1", mid)
    if m["status"] == "void":
        await pool.execute("DELETE FROM preds WHERE match_id=$1", mid)
    elif m["status"] == "done":
        rows = await pool.fetch("SELECT user_id,h,a FROM preds WHERE match_id=$1", mid)
        await pool.executemany("UPDATE preds SET points=$1 WHERE user_id=$2 AND match_id=$3",
            [(core.points(r["h"], r["a"], m["h"], m["a"]), r["user_id"], mid) for r in rows])

async def sync():
    if not API_KEY:
        return await reload()
    today = now().date()
    params = {"competitions": "PL,PD,SA,BL1,FL1,CL",
              "dateFrom": str(today - timedelta(days=3)), "dateTo": str(today + timedelta(days=7))}
    async with ClientSession(timeout=ClientTimeout(total=30)) as s:
        async with s.get("https://api.football-data.org/v4/matches", params=params,
                         headers={"X-Auth-Token": API_KEY}) as r:
            r.raise_for_status()
            data = (await r.json())["matches"]
    for x in data:
        home, away = x["homeTeam"].get("name"), x["awayTeam"].get("name")
        if not home or not away:
            continue
        sc = x["score"]
        res = sc.get("regularTime") or sc["fullTime"]  # qo'shimcha taym hisoblanmaydi
        st = x["status"]
        status = ("done" if st in ("FINISHED", "AWARDED") and res["home"] is not None else
                  "void" if st in ("POSTPONED", "CANCELLED", "SUSPENDED") else "open")
        mid = await pool.fetchval("""INSERT INTO matches(api_id,comp,home,away,kickoff,status,h,a)
          VALUES($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT(api_id) DO UPDATE SET
          kickoff=$5,status=$6,h=$7,a=$8 WHERE NOT matches.manual AND
          (matches.kickoff,matches.status,matches.h,matches.a) IS DISTINCT FROM ($5,$6,$7,$8)
          RETURNING id""", x["id"], x["competition"]["code"], home, away,
          datetime.fromisoformat(x["utcDate"].replace("Z", "+00:00")), status,
          res["home"], res["away"])
        if mid and status != "open":
            await settle(mid)
    await reload()

# ---------- yordamchilar ----------
async def send(uid, text, **kw):
    for _ in range(3):
        try:
            await bot.send_message(uid, text, **kw)
            return True
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
        except TelegramForbiddenError:
            await pool.execute("UPDATE users SET blocked=true WHERE id=$1", uid)
            return False
        except Exception:
            logging.exception("send %s", uid)
            return False
    return False

async def ad_line():
    today = now().astimezone(core.TZ).date()
    r = await pool.fetchrow("""UPDATE ads SET shows=shows+1 WHERE id=(SELECT id FROM ads
      WHERE $1 BETWEEN start AND stop ORDER BY shows LIMIT 1) RETURNING id,text""", today)
    return f"\n\n📢 {r['text']}: {BASE}/r/{r['id']}" if r else ""

async def touch(u, ref=None):
    await pool.execute("""INSERT INTO users(id,name,ref) VALUES($1,$2,$3)
      ON CONFLICT(id) DO UPDATE SET name=$2, seen=now(), blocked=false""",
      u.id, u.full_name[:30], ref if ref != u.id else None)

# ---------- o'yin ----------
def title(m):
    return f"⚽ {m['home']} – {m['away']}\n🕒 {when(m['kickoff'])}"

def ready_matches():
    return sorted((m for v in days().values() for m in v if m["status"] == "open"
                   and timedelta() < m["kickoff"] - now() <= OPEN),
                  key=lambda m: (m["kickoff"], m["id"]))

async def my_preds(uid):
    return {r["match_id"]: r for r in
            await pool.fetch("SELECT * FROM preds WHERE user_id=$1", uid)}

def card(ms, i, mine, score=None):
    """Bitta o'yin: ➖/➕, tayyor hisoblar, oldingi/keyingi."""
    m, p = ms[i], mine.get(ms[i]["id"])
    h, a = score or ((p["h"], p["a"]) if p else (0, 0))
    mid = m["id"]
    btn = lambda t, d: Btn(text=t, callback_data=d)
    text = (f"⚽ {i + 1}/{len(ms)} · {when(m['kickoff'])}\n"
            f"{m['home']}  {h} : {a}  {m['away']}\n"
            + (f"✅ Saqlangan: {p['h']}:{p['a']}" if p else "✍️ Hali saqlanmagan"))
    rows = [[btn("➖", f"v:{mid}:{max(h - 1, 0)}:{a}"), btn(f"{m['home'][:18]}: {h}", "noop"),
             btn("➕", f"v:{mid}:{min(h + 1, 15)}:{a}")],
            [btn("➖", f"v:{mid}:{h}:{max(a - 1, 0)}"), btn(f"{m['away'][:18]}: {a}", "noop"),
             btn("➕", f"v:{mid}:{h}:{min(a + 1, 15)}")],
            [btn(f"{x}:{y}", f"s:{mid}:{x}:{y}")
             for x, y in ((1, 0), (2, 1), (1, 1), (0, 1), (1, 2))]]
    nav = [btn("✅ Saqlash", f"s:{mid}:{h}:{a}")]
    if i > 0:
        nav.insert(0, btn("⬅️", f"o:{ms[i - 1]['id']}"))
    if i < len(ms) - 1:
        nav.append(btn("➡️", f"o:{ms[i + 1]['id']}"))
    return text, Kb(inline_keyboard=rows + [nav])

def locked_lines(mine):
    """Boshlangan, hali natijasi chiqmagan o'yinlardagi tahminlar."""
    return [f"🔒 {m['home']}  {mine[m['id']]['h']}:{mine[m['id']]['a']}  {m['away']}"
            for m in sorted(CACHE, key=lambda m: m["kickoff"])
            if m["id"] in mine and m["status"] == "open" and m["kickoff"] <= now()]

def summary(ms, mine):
    lines = []
    for m in ms:
        p = mine.get(m["id"])
        score = f"{p['h']}:{p['a']}" if p else "—"
        lines.append(f"{m['home']}  {score}  {m['away']}")
    kb = Kb(inline_keyboard=[[Btn(text="✏️ O'zgartirish", callback_data=f"o:{ms[0]['id']}")]])
    return "📋 Sizning tahminlaringiz\n\n" + "\n".join(lines + locked_lines(mine)), kb

def nothing_open(mine):
    future = sorted((m for v in days().values() for m in v
                     if m["kickoff"] > now() and m["status"] == "open"),
                    key=lambda m: m["kickoff"])
    parts = []
    locked = locked_lines(mine)
    if locked:
        parts.append("⏱ Natija kutilmoqda\n" + "\n".join(locked))
    if future:
        parts.append("😌 Hozir ochiq o'yin yo'q.\nTahmin o'yinga 24 soat qolganda ochiladi.\n\n"
                     "📅 Keyingi o'yinlar\n" + "\n".join(
                     f"• {m['home']} – {m['away']}\n   🕒 {when(m['kickoff'])}, "
                     f"ochiladi: {when(m['kickoff'] - OPEN)}" for m in future[:5]))
    else:
        parts.append("😴 Hozircha rejalashtirilgan o'yin yo'q. Keyinroq kiring.")
    return "\n\n".join(parts)

def view(ms, mine, after=0):
    """Tahmin qilinmagan keyingi o'yin, bo'lmasa xulosa yoki jadval."""
    if not ms:
        return nothing_open(mine), None
    order = list(range(after, len(ms))) + list(range(min(after, len(ms))))
    i = next((i for i in order if ms[i]["id"] not in mine), None)
    return summary(ms, mine) if i is None else card(ms, i, mine)

async def show_matches(uid):
    text, kb = view(ready_matches(), await my_preds(uid))
    await send(uid, text, reply_markup=kb)

@dp.message(CommandStart(), F.chat.type == "private")
async def start(msg: Message, command: CommandObject):
    a = command.args or ""
    ref = int(a[4:]) if a.startswith("ref_") and a[4:].isdigit() else None
    await touch(msg.from_user, ref)
    await msg.answer("⚽ Xush kelibsiz!\n\nHisobni tahmin qiling, ball yig'ing va reytingda yuqoriga chiqing.\n\n"
                     "📏 Ball qoidasi (ko'pi bilan 10):\n🎯 G'olib yoki durang: 5\n"
                     "➗ To'plar farqi: +3\n🥅 Har bir jamoa gollari: +1\n\n"
                     "⏳ Tahmin o'yinga 24 soat qolganda ochiladi.\n🆓 Pul tikilmaydi.", reply_markup=MENU)
    await show_matches(msg.from_user.id)

@dp.message(F.text == "⚽ O'yinlar", F.chat.type == "private")
async def games(msg: Message):
    await touch(msg.from_user)
    await show_matches(msg.from_user.id)

@dp.callback_query(F.data == "noop")
async def noop(cb: CallbackQuery):
    await cb.answer()

@dp.callback_query(F.data.regexp(r"^(o:\d+|[vs]:\d+:\d{1,2}:\d{1,2})$"))
async def pick(cb: CallbackQuery):
    kind, mid, *nums = cb.data.split(":")
    ms = ready_matches()
    i = next((i for i, m in enumerate(ms) if m["id"] == int(mid)), None)
    if i is None:
        text, kb = view(ms, await my_preds(cb.from_user.id))
        try:
            await cb.message.edit_text(text, reply_markup=kb)
        except TelegramBadRequest:
            pass
        return await cb.answer("Bu o'yin yopilgan.", show_alert=True)
    uid, note = cb.from_user.id, None
    await touch(cb.from_user)
    score = tuple(min(int(n), 15) for n in nums) if nums else None
    if kind == "s":
        await pool.execute("""INSERT INTO preds(user_id,match_id,h,a) VALUES($1,$2,$3,$4)
          ON CONFLICT(user_id,match_id) DO UPDATE SET h=$3,a=$4""", uid, int(mid), *score)
        note = f"Saqlandi: {score[0]}:{score[1]}"
    mine = await my_preds(uid)
    if kind == "s":
        text, kb = view(ms, mine, i + 1)
    else:
        text, kb = card(ms, i, mine, score)
    try:
        await cb.message.edit_text(text, reply_markup=kb)
    except TelegramBadRequest:
        pass
    await cb.answer(note)

# ---------- reyting, profil ----------
async def table(kind, uid):
    rows = await pool.fetch(db.RANK, *core.period(kind, now()), uid)
    head = "🏆 Haftalik reyting" if kind == "week" else "📅 Oylik reyting"
    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    body = "\n".join(f"{medals.get(r['place'], str(r['place']) + '.')} {r['name']}"
                     f"{' 👈 siz' if r['user_id'] == uid else ''} — {r['pts']} ball"
                     for r in rows) or "Hali natija yo'q. Birinchi bo'ling! 🚀"
    return f"{head}\n\n{body}", next((r for r in rows if r["user_id"] == uid), None)

async def rank_view(kind, uid):
    text, me = await table(kind, uid)
    link = f"https://t.me/{(await bot.me()).username}?start=ref_{uid}"
    share = (f"Men {me['pts']} ball bilan {me['place']}-o'rindaman. Mendan o'ta olasanmi?"
             if me else "⚽ Futbol hisobini tahmin qilamizmi?")
    other = ("month", "Oylik") if kind == "week" else ("week", "Haftalik")
    kb = Kb(inline_keyboard=[[Btn(text=other[1], callback_data=f"r:{other[0]}")],
        [Btn(text="📤 Ulashish", url=f"https://t.me/share/url?url={quote(link)}&text={quote(share)}")]])
    return text + await ad_line(), kb

@dp.message(F.text == "🏆 Reyting", F.chat.type == "private")
async def rating(msg: Message):
    await touch(msg.from_user)
    text, kb = await rank_view("week", msg.from_user.id)
    await msg.answer(text, reply_markup=kb)

@dp.callback_query(F.data.in_({"r:week", "r:month"}))
async def rating_switch(cb: CallbackQuery):
    text, kb = await rank_view(cb.data[2:], cb.from_user.id)
    await cb.message.edit_text(text, reply_markup=kb)
    await cb.answer()

@dp.message(F.text == "👤 Profil", F.chat.type == "private")
async def profile(msg: Message):
    await touch(msg.from_user)
    uid = msg.from_user.id
    u = await pool.fetchrow("SELECT * FROM users WHERE id=$1", uid)
    s = await pool.fetchrow("""SELECT coalesce(sum(points),0) pts,
      count(*) FILTER (WHERE points=10) exact FROM preds WHERE user_id=$1""", uid)
    played = {core.day_of(r["kickoff"]) for r in await pool.fetch("""SELECT m.kickoff FROM preds p
      JOIN matches m ON m.id=p.match_id WHERE user_id=$1""", uid)}
    streak = 0
    for d in sorted(days(), reverse=True):
        if d in played:
            streak += 1
        elif d < core.day_of(now()):
            break
    invited = await pool.fetchval("SELECT count(*) FROM users WHERE ref=$1", uid)
    await msg.answer(f"👤 {u['name']}\n\n"
        f"⭐ Jami ball: {s['pts']}\n🎯 Aniq hisoblar: {s['exact']}\n"
        f"🏅 Eng yaxshi haftalik o'rin: {u['best'] or '—'}\n🔥 Seriya: {streak} kun\n"
        f"🧠 Hafta eksperti: {u['titles']} marta\n🤝 Taklif qilganlar: {invited}"
        + ("  🎖" if invited >= 5 else ""))

@dp.message(F.text == "🔔 Eslatma", F.chat.type == "private")
async def toggle(msg: Message):
    await touch(msg.from_user)
    on = await pool.fetchval("UPDATE users SET remind=NOT remind WHERE id=$1 RETURNING remind",
                             msg.from_user.id)
    await msg.answer("🔔 Eslatmalar yoqildi." if on else "🔕 Eslatmalar o'chirildi.")

# ---------- admin ----------
admin = F.from_user.id == ADMIN

@dp.message(Command("admin"), admin)
async def help_(msg: Message):
    await msg.answer("/oyinlar\n/yashir ID\n/korsat ID\n/qosh 25.12 20:00 | Jamoa1 | Jamoa2\n"
        "/natija ID 2:1\n/bekor ID\n/klublar\n/klubqosh Nom\n/klubochir Nom\n/stat\n"
        "/xabar matn → /yubor\n/reklama matn | https://... | 2027-01-01 | 2027-01-07\n"
        "/reklamalar\n/sinxron\n/zaxira")

@dp.message(Command("oyinlar"), admin)
async def a_games(msg: Message):
    lines = [f"{m['id']}. {when(m['kickoff'])} {m['home']} – {m['away']} [{m['status']}]"
             + (" (yashirin)" if m["hidden"] else "") for m in sorted(CACHE, key=lambda m: m["kickoff"])
             if m["home"] in CLUBSET or m["away"] in CLUBSET or m["manual"]
             if m["kickoff"] > now() - timedelta(days=2)]
    await msg.answer("\n".join(lines)[:4000] or "Yo'q")

@dp.message(Command("yashir", "korsat", "bekor", "natija"), admin)
async def a_match(msg: Message, command: CommandObject):
    try:
        args = command.args.split()
        mid = int(args[0])
        if command.command == "natija":
            h, a = map(int, args[1].split(":"))
            q, v = "status='done',manual=true,h=$2,a=$3", (h, a)
        elif command.command == "bekor":
            q, v = "status='void',manual=true", ()
        else:
            q, v = "hidden=$2", (command.command == "yashir",)
        if not await pool.fetchval(f"UPDATE matches SET {q} WHERE id=$1 RETURNING id", mid, *v):
            return await msg.answer("Bunday ID yo'q.")
    except (AttributeError, ValueError, IndexError):
        return await msg.answer("Format: /natija 5 2:1")
    await settle(mid)
    await reload()
    await msg.answer("Bajarildi.")

@dp.message(Command("qosh"), admin)
async def a_add(msg: Message, command: CommandObject):
    try:
        t, home, away = (x.strip() for x in command.args.split("|"))
        today = now().astimezone(core.TZ)
        k = datetime.strptime(f"{today.year}.{t}", "%Y.%d.%m %H:%M").replace(tzinfo=core.TZ)
        if k < today - timedelta(days=30):
            k = k.replace(year=k.year + 1)
    except (AttributeError, ValueError):
        return await msg.answer("Format: /qosh 25.12 20:00 | Jamoa1 | Jamoa2")
    await pool.execute("INSERT INTO matches(comp,home,away,kickoff,manual) VALUES('M',$1,$2,$3,true)",
                       home, away, k)
    await reload()
    await msg.answer("Qo'shildi.")

@dp.message(Command("klublar", "klubqosh", "klubochir"), admin)
async def a_clubs(msg: Message, command: CommandObject):
    if command.command == "klubqosh" and command.args:
        await pool.execute("INSERT INTO clubs VALUES($1) ON CONFLICT DO NOTHING", command.args.strip())
    if command.command == "klubochir" and command.args:
        await pool.execute("DELETE FROM clubs WHERE name=$1", command.args.strip())
    await reload()
    await msg.answer("\n".join(sorted(CLUBSET)))

@dp.message(Command("stat"), admin)
async def a_stat(msg: Message):
    r = await pool.fetchrow("""SELECT count(*) total, count(*) FILTER (WHERE blocked) blocked,
      count(*) FILTER (WHERE seen>now()-interval '1 day') AS active FROM users""")
    start_, _ = core.period("week", now())
    q = """SELECT DISTINCT user_id FROM preds p JOIN matches m ON m.id=p.match_id
           WHERE kickoff>=$1 AND kickoff<$2"""
    # o'tgan ikki to'liq hafta solishtiriladi
    a = {x["user_id"] for x in await pool.fetch(q, start_ - timedelta(14), start_ - timedelta(7))}
    b = {x["user_id"] for x in await pool.fetch(q, start_ - timedelta(7), start_)}
    total = await pool.fetchval("SELECT count(*) FROM preds")
    await msg.answer(f"Jami: {r['total']}\nBugun faol: {r['active']}\nBloklagan: {r['blocked']}\n"
        f"Tahminlar: {total}\nQaytish: {round(100 * len(a & b) / len(a)) if a else 0}%")

@dp.message(Command("xabar"), admin)
async def a_msg(msg: Message, command: CommandObject):
    if command.args:
        draft["text"] = command.args
        await msg.answer(command.args)
        await msg.answer("Sinov nusxasi yuqorida. Hammaga: /yubor")

async def broadcast(text, ids=None):
    if ids is None:
        ids = [r["id"] for r in await pool.fetch("SELECT id FROM users WHERE NOT blocked")]
    for uid in ids:
        await send(uid, text)
        await asyncio.sleep(0.05)

@dp.message(Command("yubor"), admin)
async def a_send(msg: Message):
    text = draft.pop("text", None)
    if not text:
        return await msg.answer("Avval /xabar matn")
    await msg.answer("Yuborilmoqda...")
    await broadcast(text)
    await msg.answer("Tugadi.")

@dp.message(Command("reklama"), admin)
async def a_ad(msg: Message, command: CommandObject):
    try:
        text, url, s, e = (x.strip() for x in command.args.split("|"))
        assert url.startswith("http")
        await pool.execute("INSERT INTO ads(text,url,start,stop) VALUES($1,$2,$3,$4)",
                           text, url, date.fromisoformat(s), date.fromisoformat(e))
    except (AttributeError, ValueError, AssertionError):
        return await msg.answer("Format: /reklama matn | https://... | 2027-01-01 | 2027-01-07")
    await msg.answer("Qo'shildi.")

@dp.message(Command("reklamalar"), admin)
async def a_ads(msg: Message):
    rows = await pool.fetch("SELECT * FROM ads ORDER BY id DESC LIMIT 20")
    await msg.answer("\n".join(f"{r['id']}. {r['text']} ({r['start']}–{r['stop']}) "
        f"ko'rildi {r['shows']}, bosildi {r['clicks']}" for r in rows) or "Yo'q")

@dp.message(Command("sinxron"), admin)
async def a_sync(msg: Message):
    try:
        await sync()
        await msg.answer("Yangilandi.")
    except Exception as e:
        await msg.answer(f"Xato: {type(e).__name__}: {e}"[:500])

@dp.message(Command("zaxira"), admin)
async def backup(msg: Message = None):
    data = {t: [dict(r) for r in await pool.fetch(f"SELECT * FROM {t}")]
            for t in ("users", "matches", "preds", "clubs", "sent", "ads")}
    raw = gzip.compress(json.dumps(data, default=str, ensure_ascii=False).encode())
    await bot.send_document(ADMIN, BufferedInputFile(raw, f"zaxira-{date.today()}.json.gz"))

@dp.message(F.chat.type == "private")
async def fallback(msg: Message):
    await touch(msg.from_user)
    await msg.answer("👇 Pastdagi tugmalardan birini tanlang.", reply_markup=MENU)

# ---------- rejalashtiruvchi ----------
async def once(key):
    if key in SENT:
        return False
    new = await pool.fetchval(
        "INSERT INTO sent VALUES($1) ON CONFLICT DO NOTHING RETURNING key", key)
    SENT.add(key)
    return bool(new)

async def tick():
    t = now().astimezone(core.TZ)
    today, all_days = core.day_of(t), days()
    soon = any(timedelta() < m["kickoff"] - t <= OPEN and m["status"] == "open"
               for v in all_days.values() for m in v)
    if 20 <= t.hour < 23 and soon and await once(f"open:{today}"):
        ids = [r["id"] for r in await pool.fetch(
            "SELECT id FROM users WHERE remind AND NOT blocked")]
        await broadcast("⚽ Yangi o'yinlar ochildi!\nTahminingizni qoldiring: «⚽ O'yinlar» 👇", ids)
    for d, ms in all_days.items():
        future = [m for m in ms if m["kickoff"] > t and m["status"] == "open"]
        if (future and timedelta() < ms[0]["kickoff"] - t <= timedelta(hours=1)
                and await once(f"hour:{d}")):
            ids = [r["id"] for r in await pool.fetch("""SELECT id FROM users u WHERE remind AND
              NOT blocked AND NOT EXISTS(SELECT 1 FROM preds p WHERE p.user_id=u.id
              AND p.match_id=ANY($1::int[]))""", [m["id"] for m in future])]
            await broadcast("⏰ O'yin boshlanishiga 1 soatdan kam qoldi!\nTahmin qilishga ulguring.", ids)
        finished = all(m["status"] != "open" for m in ms)
        if finished and today - timedelta(2) <= d <= today and await once(f"res:{d}"):
            rows = await pool.fetch("""SELECT p.user_id, m.home, m.away, m.h mh, m.a ma, p.h, p.a,
              p.points FROM preds p JOIN matches m ON m.id=p.match_id JOIN users u ON u.id=p.user_id
              WHERE NOT u.blocked AND p.match_id=ANY($1::int[]) AND p.points IS NOT NULL""",
              [m["id"] for m in ms])
            by_user = {}
            for r in rows:
                by_user.setdefault(r["user_id"], []).append(r)
            if not by_user:
                continue
            ad = await ad_line()
            for uid, rs in by_user.items():
                lines = "\n".join(f"⚽ {r['home']} {r['mh']}:{r['ma']} {r['away']}\n"
                                  f"     Tahminingiz {r['h']}:{r['a']} → +{r['points']} ball" for r in rs)
                _, me = await table("week", uid)
                place = ""
                if me:
                    place = f"\n\n🏆 Haftalik o'rningiz: {me['place']}"
                    await pool.execute("UPDATE users SET best=LEAST(best,$2) WHERE id=$1",
                                       uid, me["place"])
                await send(uid, f"🏁 O'yin natijalari\n\n{lines}{place}{ad}")
                await asyncio.sleep(0.05)
    # o'tgan hafta g'olibi (seshanbadan oldin barcha o'yin tugagach)
    start_, _ = core.period("week", t)
    prev = start_ - timedelta(7)
    pending = any(m["status"] == "open" and prev <= m["kickoff"] < start_
                  for v in all_days.values() for m in v)
    if t.hour >= 12 and not pending and await once(f"week:{prev.date()}"):
        rows = await pool.fetch(db.RANK, prev, start_, 0)
        if rows:
            await pool.execute("UPDATE users SET titles=titles+1 WHERE id=$1", rows[0]["user_id"])
            top = "\n".join(f"{r['place']}. {r['name']} — {r['pts']}" for r in rows[:3])
            await broadcast(f"🧠 O'tgan hafta ekspertlari\n\n{top}\n\nYangi hafta boshlandi, omad! 🍀")
    if t.hour >= 4 and await once(f"backup:{t.date()}"):
        await backup()

async def every(seconds, fn):
    while True:
        try:
            await fn()
        except Exception:
            logging.exception(fn.__name__)
        await asyncio.sleep(seconds)

# ---------- server ----------
async def redirect(req):
    url = await pool.fetchval("UPDATE ads SET clicks=clicks+1 WHERE id=$1 RETURNING url",
                              int(req.match_info["id"]))
    if not url:
        raise web.HTTPNotFound()
    raise web.HTTPFound(url)

async def startup(app):
    global pool
    pool = await db.connect(os.environ["DATABASE_URL"])
    SENT.update(r["key"] for r in await pool.fetch("SELECT key FROM sent"))
    await reload()
    if PUBLIC:
        await bot.set_webhook(f"{BASE}/webhook", secret_token=SECRET)
    else:
        await bot.delete_webhook()
        app["polling"] = asyncio.create_task(dp.start_polling(bot, handle_signals=False))
    app["tasks"] = [asyncio.create_task(every(1800, sync)), asyncio.create_task(every(60, tick))]

def main():
    logging.basicConfig(level=logging.INFO)
    app = web.Application()
    app.router.add_get("/", lambda r: web.Response(text="ok"))  # bazaga tegmaydi
    app.router.add_get(r"/r/{id:\d{1,9}}", redirect)
    if PUBLIC:
        SimpleRequestHandler(dp, bot, secret_token=SECRET).register(app, path="/webhook")
        setup_application(app, dp, bot=bot)
    app.on_startup.append(startup)
    web.run_app(app, host="0.0.0.0" if PUBLIC else "127.0.0.1", port=PORT)

if __name__ == "__main__":
    main()
