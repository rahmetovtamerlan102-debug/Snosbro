# bot.py
# Python 3.9+
# Требуется: python-telegram-bot==20.7, aiosqlite, telethon, aiohttp

import io
import os
import logging
import sqlite3
import datetime
import asyncio
import time
import aiohttp
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    MessageHandler, filters, ContextTypes, ConversationHandler
)
import ai_texts
import reporter

TOKEN = os.environ["BOT_TOKEN"]
ADMIN_ID = int(os.environ["ADMIN_ID"])
CHANNEL_SUB = os.environ["CHANNEL_SUB"]
LOG_CHANNEL = int(os.environ["LOG_CHANNEL"])
DB_PATH = os.environ.get("DB_PATH", "bot_database.db")
BANNER_PATH = os.environ.get("BANNER_PATH", "баннер-фото.jpg")

MAIN_TEXT = "<blockquote>Приветствую, это BobSnos, используй кнопки для отправки!</blockquote>"

WAIT_TYPE, WAIT_METHOD, WAIT_TARGET = range(3)

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger("bot")

SCENARIO_MAP = {
    "bot_pers": {"category": "Бот", "method": "Перс. данные"},
    "bot_pav": {"category": "Бот", "method": "ПАВ (Наркотики)"},
    "bot_cp": {"category": "Бот", "method": "Детск×е п×рн×"},
    "channel_pers": {"category": "Канал", "method": "Перс. данные"},
    "channel_pav": {"category": "Канал", "method": "ПАВ (Наркотики)"},
    "channel_transit": {"category": "Канал", "method": "Переходники"},
    "message_pers": {"category": "Сообщение", "method": "Перс. данные"},
    "message_pav": {"category": "Сообщение", "method": "Наркотики"},
    "message_spam": {"category": "Сообщение", "method": "Спам/мошенничество"},
}

_BANNER_BYTES: bytes | None = None


async def _load_banner_bytes() -> bytes | None:
    global _BANNER_BYTES
    if _BANNER_BYTES is not None:
        return _BANNER_BYTES
    if not os.path.exists(BANNER_PATH):
        logger.warning(f"Banner not found: {BANNER_PATH}")
        return None
    try:
        with open(BANNER_PATH, "rb") as f:
            _BANNER_BYTES = f.read()
        logger.info(f"Banner loaded: {len(_BANNER_BYTES)} bytes")
        return _BANNER_BYTES
    except Exception as e:
        logger.warning(f"Banner read failed: {e}")
    return None


async def safe_edit(query, text, reply_markup=None):
    try:
        if query.message.photo or query.message.animation or query.message.video:
            await query.message.edit_caption(caption=text, reply_markup=reply_markup, parse_mode="HTML")
        else:
            await query.message.edit_text(text=text, reply_markup=reply_markup, parse_mode="HTML")
    except Exception as e:
        if "Message is not modified" in str(e):
            return
        try:
            await query.message.delete()
            await query.message.reply_text(text, reply_markup=reply_markup, parse_mode="HTML")
        except Exception:
            pass


def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS users (user_id INTEGER PRIMARY KEY, balance INTEGER DEFAULT 0, sub_expiry TEXT DEFAULT NULL, orders INTEGER DEFAULT 0, is_banned INTEGER DEFAULT 0)''')
    c.execute('''CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, target TEXT, date TEXT)''')
    c.execute('''CREATE TABLE IF NOT EXISTS whitelist (username TEXT PRIMARY KEY)''')
    c.execute('''CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)''')
    c.execute('''CREATE TABLE IF NOT EXISTS user_cooldowns (user_id INTEGER PRIMARY KEY, last_time REAL)''')
    c.execute('''CREATE TABLE IF NOT EXISTS target_cooldowns (target TEXT PRIMARY KEY, last_time REAL)''')
    c.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('maintenance', '0')")
    conn.commit()
    conn.close()


def get_db():
    return sqlite3.connect(DB_PATH)


def is_admin(user_id):
    return user_id == ADMIN_ID


def is_maintenance():
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT value FROM settings WHERE key = 'maintenance'")
    row = c.fetchone()
    conn.close()
    return row and row[0] == '1'


def check_sub(user_id):
    if is_admin(user_id):
        return True
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT sub_expiry FROM users WHERE user_id = ?", (user_id,))
    row = c.fetchone()
    conn.close()
    if row and row[0]:
        expiry = datetime.datetime.strptime(row[0], "%Y-%m-%d").date()
        return expiry >= datetime.date.today()
    return False


async def check_channel_sub(bot, user_id):
    if is_admin(user_id):
        return True
    try:
        member = await bot.get_chat_member(chat_id=CHANNEL_SUB, user_id=user_id)
        return member.status not in ('left', 'kicked')
    except Exception:
        return False


def is_banned(user_id):
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT is_banned FROM users WHERE user_id = ?", (user_id,))
    row = c.fetchone()
    conn.close()
    return row[0] == 1 if row else False


def register_user(user_id):
    conn = get_db()
    c = conn.cursor()
    c.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,))
    conn.commit()
    conn.close()


def check_cooldowns(user_id, target=None):
    if is_admin(user_id):
        return True, ""
    now = time.time()
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT last_time FROM user_cooldowns WHERE user_id = ?", (user_id,))
    row = c.fetchone()
    if row and (now - row[0] < 180):
        left = int(180 - (now - row[0]))
        conn.close()
        return False, f"Подождите {left} сек. перед следующей атакой."
    if target:
        target = target.lower().lstrip('@')
        c.execute("SELECT last_time FROM target_cooldowns WHERE target = ?", (target,))
        row = c.fetchone()
        if row and (now - row[0] < 10800):
            left_hrs = round((10800 - (now - row[0])) / 3600, 1)
            conn.close()
            return False, f"Эту цель недавно атаковали. Подождите {left_hrs} ч."
    conn.close()
    return True, ""


def set_cooldowns(user_id, target):
    if is_admin(user_id):
        return
    now = time.time()
    target = target.lower().lstrip('@')
    conn = get_db()
    c = conn.cursor()
    c.execute("INSERT OR REPLACE INTO user_cooldowns (user_id, last_time) VALUES (?, ?)", (user_id, now))
    c.execute("INSERT OR REPLACE INTO target_cooldowns (target, last_time) VALUES (?, ?)", (target, now))
    conn.commit()
    conn.close()


def get_main_keyboard(user_id):
    keyboard = [
        [InlineKeyboardButton("Атака", callback_data="attack"), InlineKeyboardButton("Профиль", callback_data="profile")],
        [InlineKeyboardButton("Купить подписку", callback_data="buy_sub")]
    ]
    if is_admin(user_id):
        keyboard.append([InlineKeyboardButton("Админ панель", callback_data="admin_panel")])
    return InlineKeyboardMarkup(keyboard)


async def send_main_menu(update: Update, context: ContextTypes.DEFAULT_TYPE, edit=False):
    user_id = update.effective_user.id
    keyboard = get_main_keyboard(user_id)
    photo_bytes = await _load_banner_bytes()

    if edit and update.callback_query:
        try:
            await update.callback_query.message.delete()
        except Exception:
            pass
        if photo_bytes:
            try:
                await context.bot.send_photo(
                    chat_id=user_id, photo=io.BytesIO(photo_bytes),
                    caption=MAIN_TEXT, reply_markup=keyboard, parse_mode="HTML",
                )
                return
            except Exception as e:
                logger.warning(f"send_photo failed: {e}")
        await context.bot.send_message(chat_id=user_id, text=MAIN_TEXT,
                                       reply_markup=keyboard, parse_mode="HTML")
        return

    if photo_bytes:
        try:
            await update.message.reply_photo(
                photo=io.BytesIO(photo_bytes), caption=MAIN_TEXT,
                reply_markup=keyboard, parse_mode="HTML",
            )
            return
        except Exception as e:
            logger.warning(f"reply_photo failed: {e}")
    await update.message.reply_text(text=MAIN_TEXT, reply_markup=keyboard, parse_mode="HTML")


async def execute_attack_and_log(target: str, user, scenario: str, context: ContextTypes.DEFAULT_TYPE, msg):
    scen_info = SCENARIO_MAP.get(scenario, {"category": "Неизвестно", "method": "Неизвестно"})
    name = f"{user.first_name or ''} {user.last_name or ''}".strip()
    username = f"@{user.username}" if user.username else "нет"
    user_info = f"{name} ({username}) [{user.id}]"
    now_str = datetime.datetime.now().strftime("%d.%m.%Y %H:%M")
    session_count = len(reporter.load_sessions())
    target_display = target if target.startswith("http") else f"@{target}"

    launch_text = (
        f"🎧 Лог отпр^вки: Запуск (Bot)\n"
        f"├─> Отпр^витель ─ {user_info}\n"
        f"├─> Раздел ─ {scen_info['category']}\n"
        f"├─> Мет^д ─ {scen_info['method']}\n"
        f"├─> Цель ─ {target_display}\n"
        f"└─> Сессий в базе ─ {session_count}\n\n"
        f"({now_str})"
    )
    try:
        await context.bot.send_message(chat_id=LOG_CHANNEL, text=launch_text)
    except Exception as e:
        logger.error(f"log send failed: {e}")

    total_reports = len(reporter.SCENARIOS[scenario]["reports"]) * session_count
    current_report = 0

    async def progress_cb(inc):
        nonlocal current_report
        current_report += inc
        percent = int((current_report / total_reports) * 100) if total_reports > 0 else 100
        filled = int(10 * percent // 100)
        bar = "▰" * filled + "▱" * (10 - filled)
        text = f"⏳ Выполняю атаку...\n{bar} {percent}%\nОбработано: {current_report}/{total_reports}"
        try:
            await msg.edit_text(text)
        except Exception:
            pass

    try:
        success, fail, used_ai, report_meta = await reporter.run_reporter_with_meta(target, scenario, progress_cb)
        end_tag = "ИИ текст" if used_ai else "стандартно"
        end_now = datetime.datetime.now().strftime("%d.%m.%Y %H:%M")

        bot_label = report_meta.get("bot_label", "(обычно)")
        mode = report_meta.get("mode", "peer")
        if bot_label != "(обычно)" and mode != "message":
            bot_line = f"{bot_label} (fallback peer)"
        else:
            bot_line = bot_label

        extra_line = ""
        if report_meta.get("last_err") and bot_label != "(обычно)" and mode != "message":
            extra_line = f"├─> Ошибка ReportRequest ─ {str(report_meta['last_err'])[:80]}\n"

        complete_text = (
            f"🎧 Лог отпр^вки: Отчёт завершения\n"
            f"├─> Отпр^витель ─ {user_info}\n"
            f"├─> Раздел ─ {scen_info['category']}\n"
            f"├─> Мет^д ─ {scen_info['method']} ({end_tag})\n"
            f"├─> Цель ─ {target_display}\n"
            f"├─> Бот ─ {bot_line}\n"
            f"{extra_line}"
            f"├─> Успешно отправлено: {success}\n"
            f"├─> Неудачно отправлено: {fail}\n\n"
            f"({end_now})"
        )
        try:
            await context.bot.send_message(chat_id=LOG_CHANNEL, text=complete_text)
        except Exception as e:
            logger.error(f"log send failed: {e}")

        await msg.edit_text(
            f"✅ Атака на {target_display} завершена!\nУспешно: {success}\nНеудачно: {fail}",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("В меню", callback_data="back_to_main")]])
        )
    except Exception as e:
        logger.error(f"attack error: {e}")
        await msg.edit_text(
            f"⚠️ Ошибка: {e}",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("В меню", callback_data="back_to_main")]])
        )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    if is_maintenance() and not is_admin(user_id):
        await update.message.reply_text("<blockquote>Идут технические работы. Попробуйте позже.</blockquote>", parse_mode="HTML")
        return
    if not await check_channel_sub(context.bot, user_id):
        keyboard = [[InlineKeyboardButton("Подписаться", url=f"https://t.me/{CHANNEL_SUB[1:]}")]]
        await update.message.reply_text("<blockquote>Подпишись на канал для продолжения работы бота</blockquote>",
                                        reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="HTML")
        return
    if is_banned(user_id):
        return
    pin_msg = await update.message.reply_text(
        "<blockquote>🌐 актуальные зеркала при удалении можно найти здесь: @BobSnos</blockquote>",
        parse_mode="HTML")
    try:
        await context.bot.pin_chat_message(chat_id=update.effective_chat.id, message_id=pin_msg.message_id)
    except Exception:
        pass
    await send_main_menu(update, context)


async def back_to_main_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    await send_main_menu(update, context, edit=True)
    return ConversationHandler.END


async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    data = query.data
    back_kb = InlineKeyboardMarkup([[InlineKeyboardButton("Назад", callback_data="back_to_main")]])

    if is_maintenance() and not is_admin(user_id):
        await safe_edit(query, "<blockquote>Идут технические работы.</blockquote>", back_kb)
        return

    if data == "attack":
        if not check_sub(user_id) or not await check_channel_sub(context.bot, user_id):
            await safe_edit(query, "<blockquote>У вас нет подписки.</blockquote>", back_kb)
            return
        keyboard = [
            [InlineKeyboardButton("Бот", callback_data="type_bot"), InlineKeyboardButton("Канал", callback_data="type_channel")],
            [InlineKeyboardButton("Сообщение", callback_data="type_message")],
            [InlineKeyboardButton("Назад", callback_data="back_to_main")]
        ]
        await safe_edit(query, "<blockquote>Выберите тип:</blockquote>", InlineKeyboardMarkup(keyboard))
        return WAIT_TYPE
    elif data == "profile":
        conn = get_db()
        c = conn.cursor()
        c.execute("SELECT balance, sub_expiry, orders FROM users WHERE user_id = ?", (user_id,))
        row = c.fetchone()
        conn.close()
        sub_status, expiry = "отсутствует", "—"
        if row and row[1]:
            expiry_date = datetime.datetime.strptime(row[1], "%Y-%m-%d").date()
            if expiry_date >= datetime.date.today():
                sub_status, expiry = "присутствует", row[1]
        text = f"<blockquote>Айди: <code>{user_id}</code>\nБаланс: {row[0]} руб.\nПодписка: {sub_status}\nДата истечения: {expiry}\nЗаказов: {row[2]}</blockquote>"
        await safe_edit(query, text, back_kb)
    elif data == "buy_sub":
        await safe_edit(query, "<blockquote>Для покупки подписки обратитесь к @mvdreport</blockquote>", back_kb)
    elif data == "admin_panel":
        if not is_admin(user_id):
            await query.answer("Нет доступа", show_alert=True)
            return
        text = (
            "<blockquote><b>Админ панель</b>\n"
            "/check — проверка сессий\n"
            "/ras текст — рассылка\n"
            "/tr — тех. работы\n"
            "/sub id дд.мм.гггг — подписка\n"
            "/ban id — бан\n"
            "/unban id — разбан</blockquote>"
        )
        await safe_edit(query, text, back_kb)


async def step_type_selected(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    context.user_data['type'] = data
    if data == "type_bot":
        keyboard = [
            [InlineKeyboardButton("Перс. данные", callback_data="scen_bot_pers")],
            [InlineKeyboardButton("ПАВ (Наркотики)", callback_data="scen_bot_pav")],
            [InlineKeyboardButton("Детск×е п×рн×", callback_data="scen_bot_cp")],
            [InlineKeyboardButton("Назад", callback_data="attack")]
        ]
        await safe_edit(query, "<blockquote>Выберите метод:</blockquote>", InlineKeyboardMarkup(keyboard))
        return WAIT_METHOD
    elif data == "type_channel":
        keyboard = [
            [InlineKeyboardButton("Перс. данные", callback_data="scen_channel_pers")],
            [InlineKeyboardButton("ПАВ (Наркотики)", callback_data="scen_channel_pav")],
            [InlineKeyboardButton("Переходники", callback_data="scen_channel_transit")],
            [InlineKeyboardButton("Назад", callback_data="attack")]
        ]
        await safe_edit(query, "<blockquote>Выберите метод:</blockquote>", InlineKeyboardMarkup(keyboard))
        return WAIT_METHOD
    elif data == "type_message":
        keyboard = [
            [InlineKeyboardButton("Перс. данные", callback_data="scen_message_pers")],
            [InlineKeyboardButton("Наркотики", callback_data="scen_message_pav")],
            [InlineKeyboardButton("Спам/мошенничество", callback_data="scen_message_spam")],
            [InlineKeyboardButton("Назад", callback_data="attack")]
        ]
        await safe_edit(query, "<blockquote>Выберите подтип:</blockquote>", InlineKeyboardMarkup(keyboard))
        return WAIT_METHOD


async def step_method_selected(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    scenario_key = query.data.replace("scen_", "")
    context.user_data['scenario'] = scenario_key
    if scenario_key.startswith("channel_") or scenario_key.startswith("message_"):
        text = "<blockquote>Введите ссылку на сообщение (например: https://t.me/name/123 или https://t.me/c/123456789/123):</blockquote>"
    else:
        text = "<blockquote>Введите юзернейм бота (с @ или без):</blockquote>"
    await safe_edit(query, text, InlineKeyboardMarkup([[InlineKeyboardButton("Назад", callback_data="attack")]]))
    return WAIT_TARGET


async def receive_target(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw_target = update.message.text.strip()
    user_id = update.effective_user.id
    scenario = context.user_data.get('scenario') or ''

    if scenario.startswith("message_") or scenario.startswith("channel_"):
        if "t.me/" not in raw_target:
            await update.message.reply_text(
                "<blockquote>Неверная ссылка. Введите ссылку вида https://t.me/name/123</blockquote>",
                parse_mode="HTML")
            return WAIT_TARGET
        target = raw_target
    else:
        if "t.me/" in raw_target:
            parts = raw_target.split("t.me/")[-1].split("/")
            target = parts[0]
        else:
            target = raw_target.lstrip('@')

    target_display = target if target.startswith("http") else f"@{target}"
    can_attack, err_msg = check_cooldowns(user_id, target)
    if not can_attack:
        await update.message.reply_text(f"<blockquote>{err_msg}</blockquote>", parse_mode="HTML",
                                        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("В меню", callback_data="back_to_main")]]))
        return ConversationHandler.END

    set_cooldowns(user_id, target)
    msg = await update.message.reply_text(f"<blockquote>Атака на {target_display} запущена...</blockquote>", parse_mode="HTML")
    asyncio.create_task(execute_attack_and_log(target, update.effective_user, scenario, context, msg))

    conn = get_db()
    c = conn.cursor()
    c.execute("INSERT INTO orders (user_id, target, date) VALUES (?, ?, ?)",
              (user_id, target, datetime.datetime.now().strftime("%Y-%m-%d %H:%M")))
    c.execute("UPDATE users SET orders = orders + 1 WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()
    return ConversationHandler.END


async def admin_check_sessions(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    msg = await update.message.reply_text("<blockquote>Проверяю сессии...</blockquote>", parse_mode="HTML")
    valid, invalid = await reporter.check_all_sessions()
    text = f"<blockquote><b>Результаты:</b>\n✅ Валидных: {len(valid)}\n❌ Мертвых: {len(invalid)}\n\n"
    if invalid:
        text += "<b>Мертвые:</b>\n"
        for inv in invalid[:15]:
            text += f"• {inv}\n"
        if len(invalid) > 15:
            text += f"...и еще {len(invalid)-15} шт.\n"
    text += "</blockquote>"
    await msg.edit_text(text, parse_mode="HTML")


async def admin_ras(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    text = update.message.text.replace("/ras ", "").strip()
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT user_id FROM users WHERE is_banned = 0")
    users = c.fetchall()
    conn.close()
    for u in users:
        try:
            await context.bot.send_message(chat_id=u[0], text=text)
            await asyncio.sleep(0.05)
        except Exception:
            pass
    await update.message.reply_text("Рассылка завершена.")


async def admin_tr(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT value FROM settings WHERE key = 'maintenance'")
    current = c.fetchone()[0]
    new_val = '0' if current == '1' else '1'
    c.execute("UPDATE settings SET value = ? WHERE key = 'maintenance'", (new_val,))
    conn.commit()
    conn.close()
    await update.message.reply_text(f"Тех. работы: {'ВКЛ' if new_val == '1' else 'ВЫКЛ'}")


async def admin_sub(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    try:
        tid = int(context.args[0])
        date_obj = datetime.datetime.strptime(context.args[1], "%d.%m.%Y").strftime("%Y-%m-%d")
        conn = get_db()
        c = conn.cursor()
        c.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (tid,))
        c.execute("UPDATE users SET sub_expiry = ? WHERE user_id = ?", (date_obj, tid))
        conn.commit()
        conn.close()
        await update.message.reply_text("Выдано.")
    except Exception:
        await update.message.reply_text("Формат: /sub id дд.мм.гггг")


async def admin_ban(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    try:
        tid = int(context.args[0])
        conn = get_db()
        c = conn.cursor()
        c.execute("UPDATE users SET is_banned = 1 WHERE user_id = ?", (tid,))
        conn.commit()
        conn.close()
        await update.message.reply_text("Забанен.")
    except Exception:
        pass


async def admin_unban(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    try:
        tid = int(context.args[0])
        conn = get_db()
        c = conn.cursor()
        c.execute("UPDATE users SET is_banned = 0 WHERE user_id = ?", (tid,))
        conn.commit()
        conn.close()
        await update.message.reply_text("Разбанен.")
    except Exception:
        pass


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("<blockquote>Отменено.</blockquote>", parse_mode="HTML",
                                    reply_markup=get_main_keyboard(update.effective_user.id))
    return ConversationHandler.END


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.error("Unhandled PTB error", exc_info=context.error)


def main():
    init_db()
    app = Application.builder().token(TOKEN).connect_timeout(10.0).read_timeout(10.0).build()

    conv_handler = ConversationHandler(
        entry_points=[CallbackQueryHandler(button_handler, pattern="^attack$")],
        states={
            WAIT_TYPE: [CallbackQueryHandler(step_type_selected, pattern="^type_")],
            WAIT_METHOD: [
                CallbackQueryHandler(step_method_selected, pattern="^scen_"),
                CallbackQueryHandler(button_handler, pattern="^attack$"),
            ],
            WAIT_TARGET: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_target)],
        },
        fallbacks=[CommandHandler("cancel", cancel),
                   CallbackQueryHandler(back_to_main_handler, pattern="^back_to_main$")],
        per_message=False
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(conv_handler)
    app.add_handler(CallbackQueryHandler(back_to_main_handler, pattern="^back_to_main$"))
    app.add_handler(CallbackQueryHandler(button_handler, pattern="^(profile|buy_sub|admin_panel)$"))

    app.add_handler(CommandHandler("check", admin_check_sessions))
    app.add_handler(CommandHandler("ras", admin_ras))
    app.add_handler(CommandHandler("tr", admin_tr))
    app.add_handler(CommandHandler("sub", admin_sub))
    app.add_handler(CommandHandler("ban", admin_ban))
    app.add_handler(CommandHandler("unban", admin_unban))

    app.add_error_handler(error_handler)
    print("Бот запущен.")
    app.run_polling()


if __name__ == "__main__":
    main()
