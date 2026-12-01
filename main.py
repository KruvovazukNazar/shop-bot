import asyncio
import html
import io
import json
import logging

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
                           KeyboardButton, Message, ReplyKeyboardMarkup, ReplyKeyboardRemove)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiohttp import web

import plan as planlib
import sitesync
from config import ADMIN_IDS, BOT_TOKEN, DB_PATH, SITE_DATABASE_URL, STATUSES, WEB_PORT, WEBHOOK_SECRET
from db import DB

logging.basicConfig(level=logging.INFO)
router = Router()
db = DB(DB_PATH)
PAGE = 8
esc = html.escape
is_admin = lambda uid: uid in ADMIN_IDS
st_label = lambda s: STATUSES.get(s, s)
st_icon = lambda s: st_label(s).split()[0]

BTN_ORDER, BTN_NEW, BTN_LIST, BTN_MINE, BTN_SKIP = "➕ Залишити замовлення", "➕ Нове замовлення", "📋 Замовлення", "📦 Мої замовлення", "Пропустити"


class Form(StatesGroup):
    name = State()
    phone = State()
    comment = State()
    plan = State()


class NoteForm(StatesGroup):
    text = State()


def main_kb(uid: int) -> ReplyKeyboardMarkup:
    rows = [[KeyboardButton(text=BTN_LIST), KeyboardButton(text=BTN_NEW)]] if is_admin(uid) else \
           [[KeyboardButton(text=BTN_ORDER)], [KeyboardButton(text=BTN_MINE)]]
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def skip_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=BTN_SKIP)]], resize_keyboard=True)


# ---------- картка замовлення ----------
def card(o: dict) -> str:
    lines = [f"<b>Замовлення #{o['id']}</b> · {esc(st_label(o['status']))}",
             f"👤 {esc(o['name'])}", f"📞 {esc(o['phone'])}"]
    if o.get("username"):
        lines.append(f"✈️ @{esc(o['username'])}")
    if o.get("comment"):
        lines.append(f"💬 {esc(o['comment'])}")
    if o.get("plan_json"):
        try:
            lines.append("📐 План: " + planlib.summary(planlib.counts(json.loads(o["plan_json"]))))
        except Exception:
            lines.append("📐 План: є файл")
    if o.get("estimate"):
        lines.append(f"💰 ≈ {o['estimate']:,} грн".replace(",", " "))
    src = {"bot": "бот", "site": "сайт", "admin": "адміністратор"}.get(o["source"], o["source"])
    lines.append(f"🌐 Джерело: {src} · 🕒 {o['created_at']}")
    if o.get("note"):
        lines.append(f"📝 Нотатка: {esc(o['note'])}")
    return "\n".join(lines)


def card_kb(o: dict) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(*[InlineKeyboardButton(text=("✔ " if o["status"] == k else "") + v, callback_data=f"st:{o['id']}:{k}")
             for k, v in STATUSES.items()])
    extra = []
    if o.get("plan_json"):
        extra.append(InlineKeyboardButton(text="📎 Файл плану", callback_data=f"pf:{o['id']}"))
    extra.append(InlineKeyboardButton(text="📝 Нотатка", callback_data=f"nt:{o['id']}"))
    kb.row(*extra)
    kb.row(InlineKeyboardButton(text="🗑 Видалити", callback_data=f"dl:{o['id']}"),
           InlineKeyboardButton(text="◀ До списку", callback_data="ol:all:0"))
    return kb.as_markup()


async def notify_admins(bot: Bot, order_id: int):
    o = await db.get(order_id)
    for aid in ADMIN_IDS:
        try:
            await bot.send_message(aid, "🔔 <b>Нове замовлення</b>\n\n" + card(o), reply_markup=card_kb(o))
        except Exception as e:  # адмін міг не натиснути /start
            logging.warning("notify %s: %s", aid, e)


# ---------- список ----------
async def list_view(status: str, page: int):
    counts = await db.counts()
    total = sum(counts.values())
    n = total if status == "all" else counts.get(status, 0)
    rows = await db.list(None if status == "all" else status, PAGE, page * PAGE)
    head = " · ".join(f"{st_label(k)}: {counts.get(k, 0)}" for k in STATUSES)
    flt = "Усі" if status == "all" else st_label(status)
    text = f"<b>Замовлення</b> (усього {total})\n{head}\n\nФільтр: <b>{esc(flt)}</b>" + ("" if rows else "\n\nПорожньо.")
    kb = InlineKeyboardBuilder()
    for o in rows:
        mark = "📎 " if o["has_plan"] else ""
        kb.row(InlineKeyboardButton(text=f"{st_icon(o['status'])} #{o['id']} · {o['name'][:20]} {mark}".strip(),
                                    callback_data=f"o:{o['id']}"))
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀", callback_data=f"ol:{status}:{page - 1}"))
    if (page + 1) * PAGE < n:
        nav.append(InlineKeyboardButton(text="▶", callback_data=f"ol:{status}:{page + 1}"))
    if nav:
        kb.row(*nav)
    filters = [("all", "Усі")] + [(k, st_icon(k)) for k in STATUSES]
    kb.row(*[InlineKeyboardButton(text=("• " if status == k else "") + lbl, callback_data=f"ol:{k}:0") for k, lbl in filters])
    return text, kb.as_markup()


async def show(cb: CallbackQuery, text: str, kb):
    try:
        await cb.message.edit_text(text, reply_markup=kb)
    except TelegramBadRequest:
        pass


def admin_only(cb: CallbackQuery) -> bool:
    return is_admin(cb.from_user.id)


# ---------- команди ----------
@router.message(CommandStart())
async def start(m: Message, state: FSMContext):
    await state.clear()
    who = "Ви адміністратор: тут приходять замовлення." if is_admin(m.from_user.id) else \
          "Привіт! Тут можна залишити замовлення на розумний дім. Якщо ви збирали план на сайті, прикріпіть його файл."
    await m.answer(f"👋 {who}", reply_markup=main_kb(m.from_user.id))


@router.message(Command("myid"))
async def myid(m: Message):
    await m.answer(f"Ваш Telegram ID: <code>{m.from_user.id}</code>")


@router.message(Command("cancel"))
async def cancel(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("Скасовано.", reply_markup=main_kb(m.from_user.id))


@router.message(Command("orders"))
@router.message(F.text == BTN_LIST)
async def orders_cmd(m: Message):
    if not is_admin(m.from_user.id):
        return await m.answer("Немає доступу.")
    text, kb = await list_view("new", 0)
    await m.answer(text, reply_markup=kb)


async def do_sync(m: Message, bot: Bot, reset: bool):
    if not is_admin(m.from_user.id):
        return await m.answer("Немає доступу.")
    if not SITE_DATABASE_URL:
        return await m.answer("SITE_DATABASE_URL не задано в .env — звʼязок із сайтом вимкнено.")
    try:
        n, total, top = await sitesync.run_sync(db, lambda oid: notify_admins(bot, oid), reset)
    except Exception as e:
        err = str(e)
        hint = "\n\nТаблиці Lead ще немає: на Vercel зробіть Redeploy з prisma db push у команді build." if "does not exist" in err else ""
        return await m.answer(f"❌ Не вдалося прочитати базу сайту:\n<code>{esc(err)[:300]}</code>{hint}")
    last = await db.get_state("last_site_id")
    await m.answer(f"✅ Звʼязок із базою сайту працює.\nЗаявок у базі сайту: <b>{total}</b> (останній id: {top})\n"
                   f"Імпортовано зараз: <b>{n}</b>\nБот дійшов до id: {last}"
                   + ("\n\nУ базі сайту ще немає заявок. Надішліть тестову з /contacts." if total == 0 else "")
                   + (f"\n\nЯкщо потрібні заявки, надіслані ДО першого запуску бота, виконайте /import_all." if n == 0 and total else ""))


@router.message(Command("sync"))
async def sync_cmd(m: Message, bot: Bot):
    await do_sync(m, bot, False)


@router.message(Command("import_all"))
async def import_all_cmd(m: Message, bot: Bot):
    await do_sync(m, bot, True)


@router.message(F.text == BTN_MINE)
async def mine(m: Message):
    rows = await db.user_orders(m.from_user.id)
    if not rows:
        return await m.answer("У вас ще немає замовлень.")
    await m.answer("<b>Ваші замовлення</b>\n" + "\n".join(f"#{r['id']} · {r['created_at']} · {esc(st_label(r['status']))}" for r in rows))


# ---------- оформлення замовлення ----------
@router.message(F.text.in_({BTN_ORDER, BTN_NEW}))
async def order_start(m: Message, state: FSMContext):
    await state.set_state(Form.name)
    await m.answer("Як вас звати? (/cancel — скасувати)", reply_markup=ReplyKeyboardRemove())


@router.message(Form.name, F.text)
async def f_name(m: Message, state: FSMContext):
    name = m.text.strip()[:100]
    if len(name) < 2:
        return await m.answer("Введіть імʼя (мінімум 2 символи).")
    await state.update_data(name=name)
    await state.set_state(Form.phone)
    kb = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="📞 Надіслати мій номер", request_contact=True)]], resize_keyboard=True)
    await m.answer("Номер телефону? Натисніть кнопку або введіть вручну.", reply_markup=kb)


@router.message(Form.phone)
async def f_phone(m: Message, state: FSMContext):
    phone = m.contact.phone_number if m.contact else (m.text or "").strip()
    if sum(ch.isdigit() for ch in phone) < 9:
        return await m.answer("Не схоже на номер. Спробуйте ще раз, наприклад +380501234567.")
    await state.update_data(phone=phone[:30])
    await state.set_state(Form.comment)
    await m.answer("Коментар до замовлення? (що хочете автоматизувати, побажання)", reply_markup=skip_kb())


@router.message(Form.comment, F.text)
async def f_comment(m: Message, state: FSMContext):
    await state.update_data(comment=None if m.text == BTN_SKIP else m.text.strip()[:1000])
    await state.set_state(Form.plan)
    await m.answer("Надішліть файл плану з сайту (<b>.json</b>, кнопка «Завантажити план» у конструкторі) "
                   "або натисніть «Пропустити».", reply_markup=skip_kb())


async def finish(m: Message, state: FSMContext, bot: Bot, plan_data=None, filename=None):
    d = await state.get_data()
    est = None
    if plan_data:
        est = planlib.estimate(planlib.counts(plan_data))
    admin = is_admin(m.from_user.id)
    oid = await db.add(source="admin" if admin else "bot", name=d["name"], phone=d["phone"], comment=d.get("comment"),
                       user_id=None if admin else m.from_user.id, username=None if admin else m.from_user.username,
                       plan_json=json.dumps(plan_data, ensure_ascii=False) if plan_data else None,
                       plan_filename=filename, estimate=est)
    await state.clear()
    await m.answer(f"✅ Замовлення #{oid} прийнято!" + ("" if admin else " Ми звʼяжемося з вами, а про зміну статусу повідомимо тут."),
                   reply_markup=main_kb(m.from_user.id))
    await notify_admins(bot, oid)


@router.message(Form.plan, F.document)
async def f_plan_file(m: Message, state: FSMContext, bot: Bot):
    doc = m.document
    if not (doc.file_name or "").lower().endswith(".json"):
        return await m.answer("Потрібен файл .json із сайту. Або натисніть «Пропустити».")
    if doc.file_size and doc.file_size > planlib.MAX_SIZE:
        return await m.answer("Файл завеликий (макс. 1 МБ).")
    buf = io.BytesIO()
    await bot.download(doc, destination=buf)
    try:
        data = planlib.parse_plan(buf.getvalue())
    except ValueError as e:
        return await m.answer(f"❌ {e}. Надішліть інший файл або натисніть «Пропустити».")
    await finish(m, state, bot, data, doc.file_name)


@router.message(Form.plan, F.text == BTN_SKIP)
async def f_plan_skip(m: Message, state: FSMContext, bot: Bot):
    await finish(m, state, bot)


@router.message(Form.plan)
async def f_plan_other(m: Message):
    await m.answer("Надішліть файл .json або натисніть «Пропустити».")


# ---------- дії адміністратора ----------
@router.callback_query(F.data.startswith("ol:"))
async def cb_list(cb: CallbackQuery):
    if not admin_only(cb):
        return await cb.answer("Немає доступу", show_alert=True)
    _, status, page = cb.data.split(":")
    text, kb = await list_view(status, int(page))
    await show(cb, text, kb)
    await cb.answer()


@router.callback_query(F.data.regexp(r"^o:\d+$"))
async def cb_open(cb: CallbackQuery):
    if not admin_only(cb):
        return await cb.answer("Немає доступу", show_alert=True)
    o = await db.get(int(cb.data.split(":")[1]))
    if not o:
        return await cb.answer("Замовлення не знайдено", show_alert=True)
    await show(cb, card(o), card_kb(o))
    await cb.answer()


@router.callback_query(F.data.startswith("st:"))
async def cb_status(cb: CallbackQuery, bot: Bot):
    if not admin_only(cb):
        return await cb.answer("Немає доступу", show_alert=True)
    _, oid, status = cb.data.split(":")
    if status not in STATUSES:
        return await cb.answer("Невідомий статус", show_alert=True)
    o = await db.get(int(oid))
    if not o:
        return await cb.answer("Замовлення не знайдено", show_alert=True)
    if o["status"] != status:
        await db.set_status(o["id"], status)
        o["status"] = status
        if o.get("user_id"):
            try:
                await bot.send_message(o["user_id"], f"Статус вашого замовлення #{o['id']}: <b>{esc(st_label(status))}</b>")
            except Exception:
                pass
    await show(cb, card(o), card_kb(o))
    await cb.answer("Статус змінено")


@router.callback_query(F.data.startswith("pf:"))
async def cb_planfile(cb: CallbackQuery):
    if not admin_only(cb):
        return await cb.answer("Немає доступу", show_alert=True)
    o = await db.get(int(cb.data.split(":")[1]))
    if not o or not o.get("plan_json"):
        return await cb.answer("Файлу плану немає", show_alert=True)
    name = o.get("plan_filename") or f"plan-{o['id']}.json"
    await cb.message.answer_document(BufferedInputFile(o["plan_json"].encode("utf-8"), filename=name),
                                     caption=f"План до замовлення #{o['id']}")
    await cb.answer()


@router.callback_query(F.data.startswith("nt:"))
async def cb_note(cb: CallbackQuery, state: FSMContext):
    if not admin_only(cb):
        return await cb.answer("Немає доступу", show_alert=True)
    await state.set_state(NoteForm.text)
    await state.update_data(order_id=int(cb.data.split(":")[1]))
    await cb.message.answer("Надішліть текст нотатки (або «-», щоб очистити).")
    await cb.answer()


@router.message(NoteForm.text, F.text)
async def note_text(m: Message, state: FSMContext):
    if not is_admin(m.from_user.id):
        return
    oid = (await state.get_data())["order_id"]
    await db.set_note(oid, None if m.text.strip() == "-" else m.text.strip()[:500])
    await state.clear()
    o = await db.get(oid)
    await m.answer("Нотатку збережено.\n\n" + card(o), reply_markup=card_kb(o))


@router.callback_query(F.data.startswith("dl:"))
async def cb_delete(cb: CallbackQuery):
    if not admin_only(cb):
        return await cb.answer("Немає доступу", show_alert=True)
    oid = cb.data.split(":")[1]
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Так, видалити", callback_data=f"dy:{oid}"),
                                                InlineKeyboardButton(text="Скасувати", callback_data=f"o:{oid}")]])
    await show(cb, f"Видалити замовлення #{oid}? Це незворотно.", kb)
    await cb.answer()


@router.callback_query(F.data.startswith("dy:"))
async def cb_delete_yes(cb: CallbackQuery):
    if not admin_only(cb):
        return await cb.answer("Немає доступу", show_alert=True)
    await db.delete(int(cb.data.split(":")[1]))
    text, kb = await list_view("all", 0)
    await show(cb, text, kb)
    await cb.answer("Видалено")


# ---------- прийом заявок із сайту ----------
async def lead_handler(request: web.Request) -> web.Response:
    if WEBHOOK_SECRET and request.headers.get("X-Secret") != WEBHOOK_SECRET:
        return web.json_response({"error": "forbidden"}, status=403)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "bad json"}, status=400)
    name, phone = str(data.get("name", "")).strip()[:100], str(data.get("phone", "")).strip()[:30]
    if len(name) < 2 or sum(ch.isdigit() for ch in phone) < 9:
        return web.json_response({"error": "name/phone"}, status=400)
    plan_data = data.get("plan") if isinstance(data.get("plan"), dict) and isinstance(data["plan"].get("devices"), list) else None
    est = planlib.estimate(planlib.counts(plan_data)) if plan_data else (int(data["estimate"]) if str(data.get("estimate", "")).isdigit() else None)
    oid = await db.add(source="site", name=name, phone=phone, comment=(str(data.get("message") or "")[:1000] or None),
                       plan_json=json.dumps(plan_data, ensure_ascii=False) if plan_data else None,
                       plan_filename="plan-from-site.json" if plan_data else None, estimate=est)
    await notify_admins(request.app["bot"], oid)
    return web.json_response({"ok": True, "id": oid})


async def main():
    if not BOT_TOKEN:
        raise SystemExit("Вкажіть BOT_TOKEN у файлі .env")
    if not ADMIN_IDS:
        logging.warning("ADMIN_IDS порожній: напишіть боту /myid і додайте свій ID у .env")
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)
    await db.init()
    sync_task = None
    if SITE_DATABASE_URL:
        sync_task = asyncio.create_task(sitesync.loop(db, lambda oid: notify_admins(bot, oid)))
    runner = None
    if WEB_PORT:
        app = web.Application()
        app["bot"] = bot
        app.router.add_post("/lead", lead_handler)
        app.router.add_get("/", lambda r: web.Response(text="ok"))
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", WEB_PORT).start()
        logging.info("Прийом заявок із сайту: порт %s, POST /lead", WEB_PORT)
    try:
        await dp.start_polling(bot)
    finally:
        if sync_task:
            sync_task.cancel()
        if runner:
            await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
