# language: Python 3.11+, file: tg_bot_reporter.py, target: Render Free Web Service / Linux
# deps: telethon>=1.43,<2 python-socks[asyncio]>=2.4 aiogram>=3.7,<4 aiohttp>=3.9
# pip install "telethon>=1.43,<2" "python-socks[asyncio]" "aiogram>=3.7,<4" aiohttp

"""
APM SnoS — бот-фронт на Render Free Web Service.

Прокси-гейт:
  MIN_ALIVE_PROXIES — порог «вообще пускать» (default 7)
  PROXY_RESERVE_WANT — сколько живых держать в резерве (default 50)
  PROXY_PROBE_MAX — сколько прокси пробовать за раунд (default 6000)

Автоподдержка резерва:
  AUTO_REFRESH_ON_START=1 — собрать резерв через 5с после старта
  PROXY_REFRESH_INTERVAL=300 — фоновый рефреш каждые 5 мин:
    • быстрая ревалидация текущего резерва через SOCKS5-хендшейк
    • если живых < PROXY_VALIDATE_BELOW × PROXY_RESERVE_WANT → пересбор источников

Сессии:
  SESSION_STRING_1 .. SESSION_STRING_20
  При смерти сессии статус пишется в summary.csv, аккаунт исключается из пула.

Команды:
  /start /menu /plans /status /proxies /proxytest /proxyping /report @t [reason] [link] /cancel

Флоу меню:
  /menu → Атака → выбор типа цели (Юзер/Канал/Бот/Сообщение) → ввод → причина → запуск
  /report @target [reason] [link] — быстрый запуск без кнопок

Шаблоны текстов жалоб:
  REPORT_TEMPLATES — RU-шаблоны по типу цели и причине (channel / bot / user / message)
  pick_report_text(reason, target_type, target) — случайный вариант per-account
"""

import asyncio
import csv
import hashlib
import os
import random
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

import aiohttp
import telethon
from aiohttp import web
from python_socks.async_.asyncio import Proxy as SocksProxy
from telethon import TelegramClient
from telethon.errors import (
    UserDeactivatedBanError, UserDeactivatedError,
    AuthKeyUnregisteredError, SessionRevokedError,
    FloodWaitError, PeerFloodError, RPCError,
    UsernameInvalidError, UsernameNotOccupiedError,
)
from telethon.sessions import StringSession
from telethon.tl.functions.contacts import ResolveUsernameRequest
from telethon.tl.functions.messages import ReportRequest
from telethon.tl.functions.account import ReportPeerRequest
from telethon.tl.types import (
    InputReportReasonSpam, InputReportReasonViolence, InputReportReasonPornography,
    InputReportReasonChildAbuse, InputReportReasonCopyright, InputReportReasonIllegalDrugs,
    InputReportReasonPersonalDetails, InputReportReasonOther,
)

from aiogram import F, Bot, Dispatcher
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
)
from aiogram.enums import ParseMode
from aiogram.client.default import DefaultBotProperties

# ─────────────────────────── КОНФИГ ───────────────────────────

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
ADMIN_IDS = {int(x) for x in os.environ.get("ADMIN_IDS", "").split(",") if x.strip().isdigit()}
API_ID = int(os.environ.get("API_ID", "0"))
API_HASH = os.environ.get("API_HASH", "")
OUT_DIR = os.environ.get("OUT_DIR", "output")
CONCURRENCY_REPORT = int(os.environ.get("CONCURRENCY_REPORT", "5"))
TIMEOUT = int(os.environ.get("TIMEOUT", "30"))
ALLOW_LIMITED = os.environ.get("ALLOW_LIMITED", "0") == "1"
JITTER = float(os.environ.get("JITTER", "2"))
MAX_SESSION_SLOTS = int(os.environ.get("MAX_SESSION_SLOTS", "20"))

PORT = int(os.environ.get("PORT", "8080"))
SELF_PING_URL = os.environ.get("SELF_PING_URL", "")
SELF_PING_INTERVAL = int(os.environ.get("SELF_PING_INTERVAL", "600"))

MIN_ALIVE_PROXIES = int(os.environ.get("MIN_ALIVE_PROXIES", "7"))
MAX_PROXY_ROUNDS = int(os.environ.get("MAX_PROXY_ROUNDS", "3"))
PROXY_CHECK_TIMEOUT = float(os.environ.get("PROXY_CHECK_TIMEOUT", "4"))
PROXY_CHECK_CONCURRENCY = int(os.environ.get("PROXY_CHECK_CONCURRENCY", "500"))
PROXY_RESERVE_WANT = int(os.environ.get("PROXY_RESERVE_WANT", "50"))
PROXY_PROBE_MAX = int(os.environ.get("PROXY_PROBE_MAX", "6000"))
MAX_PROXY_TRIES = int(os.environ.get("MAX_PROXY_TRIES", "3"))
MAX_PROXY_RECOVERY_ROUNDS = int(os.environ.get("MAX_PROXY_RECOVERY_ROUNDS", "3"))
AUTO_PROXY = os.environ.get("AUTO_PROXY", "1") == "1"

PROXY_REFRESH_INTERVAL = int(os.environ.get("PROXY_REFRESH_INTERVAL", "300"))
PROXY_VALIDATE_BELOW = float(os.environ.get("PROXY_VALIDATE_BELOW", "0.8"))
AUTO_REFRESH_ON_START = os.environ.get("AUTO_REFRESH_ON_START", "1") == "1"

BRAND = os.environ.get("BRAND", "APM SnoS")
CONTACT = os.environ.get("CONTACT", "@your_contact")
FREE_LIMIT = int(os.environ.get("FREE_LIMIT", "5"))

DEFAULT_PROXY_SOURCES = (
    "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/socks5.txt;"
    "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/socks5.txt;"
    "https://raw.githubusercontent.com/hookzof/socks5_list/master/proxy.txt;"
    "https://raw.githubusercontent.com/roosterkid/openproxylist/main/SOCKS5_RAW.txt"
)
_sources_raw = os.environ.get("PROXY_SOURCES", "").strip() or DEFAULT_PROXY_SOURCES
PROXY_SOURCES = [u.strip() for u in _sources_raw.split(";") if u.strip()]

PROXIES_ENV = os.environ.get("PROXIES", "")
PROXY_FILE = os.environ.get("PROXY_FILE", "proxies.txt")

REASON_MAP = {
    "spam": InputReportReasonSpam(), "violence": InputReportReasonViolence(),
    "porn": InputReportReasonPornography(), "child": InputReportReasonChildAbuse(),
    "copyright": InputReportReasonCopyright(), "drugs": InputReportReasonIllegalDrugs(),
    "personal": InputReportReasonPersonalDetails(), "other": InputReportReasonOther(),
}

REASON_LABELS = [
    ("spam", "Спам"),
    ("violence", "Насилие"),
    ("porn", "Порно"),
    ("child", "Детское"),
    ("copyright", "Копирайт"),
    ("drugs", "Наркотики"),
    ("personal", "Личные данные"),
    ("other", "Другое"),
]

# ─────────────────────────── ШАБЛОНЫ ТЕКСТОВ ЖАЛОБ ───────────────────────────

REPORT_TEMPLATES = {
    "channel": {
        "spam": [
            "Канал @{t} ведёт массовую спам-рассылку и публикует фишинговые ссылки. Прошу проверить и заблокировать.",
            "Данный канал @{t} рекламирует запрещённые товары и мошеннические схемы — контент нарушает правила Telegram.",
            "Канал @{t} систематически распространяет спам с вредоносными переходами. Требую принять меры.",
        ],
        "violence": [
            "Канал @{t} публикует призывы к насилию и угрозы в адрес конкретных людей.",
            "Контент канала @{t} содержит сцены жестокости и подстрекательство к агрессии.",
            "Канал @{t} распространяет материалы, разжигающие ненависть и призывающие к насилию.",
        ],
        "porn": [
            "Канал @{t} публикует порнографические материалы без возрастных ограничений.",
            "Канал @{t} распространяет контент для взрослых в открытом доступе, в том числе среди несовершеннолетних.",
            "Данный канал @{t} содержит откровенные сексуальные материалы, нарушающие правила Telegram.",
        ],
        "child": [
            "Канал @{t} содержит материалы сексуального характера с участием несовершеннолетних. Немедленно проверьте.",
            "В канале @{t} распространяется контент с признаками совращения и эксплуатации детей. Требую блокировки.",
            "Канал @{t} публикует запрещённые материалы с участием детей — это грубое нарушение правил.",
        ],
        "copyright": [
            "Канал @{t} распространяет пиратский контент, нарушающий авторские права.",
            "В канале @{t} публикуются чужие произведения без разрешения правообладателя.",
            "Канал @{t} используется для массового распространения нелицензионного контента.",
        ],
        "drugs": [
            "Канал @{t} рекламирует и продаёт наркотические вещества, содержит контакты для покупки.",
            "В канале @{t} размещены объявления о продаже запрещённых веществ и схемах употребления.",
            "Канал @{t} — площадка для сбыта наркотиков. Прошу немедленно заблокировать.",
        ],
        "personal": [
            "Канал @{t} публикует персональные данные третьих лиц без их согласия (доксинг).",
            "В канале @{t} распространяются паспортные данные и домашние адреса частных лиц.",
            "Канал @{t} занимается публикацией приватной информации людей без разрешения.",
        ],
        "other": [
            "Канал @{t} нарушает правила Telegram: публикует запрещённый контент. Прошу проверить.",
            "Содержимое канала @{t} не соответствует правилам платформы. Требую рассмотрения жалобы.",
            "Канал @{t} ведёт деятельность, нарушающую условия использования Telegram.",
        ],
    },
    "bot": {
        "spam": [
            "Бот @{t} автоматически рассылает спам и фишинговые ссылки пользователям. Прошу заблокировать.",
            "Бот @{t} используется для массовой рекламной рассылки и заманивания на мошеннические сайты.",
            "Данный бот @{t} спамит в личных сообщениях и группах. Контент нарушает правила Telegram.",
        ],
        "violence": [
            "Бот @{t} распространяет угрозы и призывы к насилию.",
            "Бот @{t} выдаёт инструкции и материалы, подстрекающие к агрессии против людей.",
            "Через бота @{t} рассылаются угрозы и запугивания в адрес конкретных лиц.",
        ],
        "porn": [
            "Бот @{t} выдаёт порнографический контент без проверки возраста.",
            "Бот @{t} предоставляет доступ к откровенным сексуальным материалам любым пользователям.",
            "Бот @{t} рассылает порнографию по запросу — контент нарушает правила платформы.",
        ],
        "child": [
            "Бот @{t} предоставляет доступ к материалам с участием несовершеннолетних. Требую блокировки.",
            "Через бота @{t} распространяется контент с признаками эксплуатации детей. Немедленно проверьте.",
            "Бот @{t} используется для обмена запрещёнными материалами с участием детей.",
        ],
        "copyright": [
            "Бот @{t} используется для скачивания пиратского контента.",
            "Бот @{t} выдаёт нелицензионные материалы в обход правообладателя.",
            "Через бота @{t} распространяется контент, нарушающий авторские права.",
        ],
        "drugs": [
            "Бот @{t} — площадка для продажи наркотических веществ.",
            "Бот @{t} рекламирует и помогает приобрести запрещённые вещества.",
            "Через бота @{t} оформляются заказы на наркотики — прошу немедленно заблокировать.",
        ],
        "personal": [
            "Бот @{t} собирает и продаёт персональные данные пользователей.",
            "Бот @{t} выдаёт приватные данные людей по запросу — нарушение правил и закона.",
            "Через бота @{t} распространяются паспортные данные и адреса без согласия лиц.",
        ],
        "other": [
            "Бот @{t} нарушает правила Telegram. Прошу проверить и принять меры.",
            "Функционал бота @{t} не соответствует правилам платформы. Требую рассмотрения жалобы.",
            "Бот @{t} используется для деятельности, запрещённой условиями Telegram.",
        ],
    },
    "user": {
        "spam": [
            "Пользователь @{t} рассылает спам и фишинговые ссылки в личных сообщениях и чатах.",
            "Пользователь @{t} ведёт массовую рекламную рассылку и заманивает на мошеннические сайты.",
            "Аккаунт @{t} используется для спама и распространения вредоносных ссылок.",
        ],
        "violence": [
            "Пользователь @{t} угрожает насилием и публикует агрессивные призывы.",
            "Аккаунт @{t} распространяет угрозы в адрес конкретных людей и призывы к расправе.",
            "Пользователь @{t} подстрекает к насилию и разжигает агрессию в чатах.",
        ],
        "porn": [
            "Пользователь @{t} рассылает порнографические материалы.",
            "Аккаунт @{t} публикует контент для взрослых в открытом доступе без ограничений.",
            "Пользователь @{t} распространяет откровенные сексуальные материалы в чатах.",
        ],
        "child": [
            "Пользователь @{t} распространяет материалы с участием несовершеннолетних. Немедленно проверьте.",
            "Аккаунт @{t} публикует контент с признаками эксплуатации детей. Требую блокировки.",
            "Пользователь @{t} вовлекает несовершеннолетних в переписку сексуального характера.",
        ],
        "copyright": [
            "Пользователь @{t} распространяет пиратский контент.",
            "Аккаунт @{t} публикует чужие произведения без разрешения правообладателя.",
            "Пользователь @{t} массово распространяет нелицензионные материалы.",
        ],
        "drugs": [
            "Пользователь @{t} рекламирует и продаёт наркотики.",
            "Аккаунт @{t} размещает объявления о продаже запрещённых веществ.",
            "Пользователь @{t} предлагает приобрести наркотики через личные сообщения.",
        ],
        "personal": [
            "Пользователь @{t} публикует персональные данные третьих лиц без согласия.",
            "Аккаунт @{t} распространяет паспортные данные и адреса частных лиц (доксинг).",
            "Пользователь @{t} занимается публикацией приватной информации людей.",
        ],
        "other": [
            "Пользователь @{t} нарушает правила Telegram. Прошу проверить.",
            "Поведение аккаунта @{t} не соответствует правилам платформы. Требую рассмотрения жалобы.",
            "Пользователь @{t} ведёт деятельность, запрещённую условиями Telegram.",
        ],
    },
    "message": {
        "spam": [
            "Конкретное сообщение в @{t} содержит спам и фишинговую ссылку. Прошу удалить и ограничить отправителя.",
            "Сообщение в @{t} — массовая рекламная рассылка с переходом на мошеннический сайт. Требую проверки.",
            "Данное сообщение в @{t} распространяет спам-контент. Прошу удалить и принять меры к автору.",
        ],
        "violence": [
            "Сообщение в @{t} содержит прямые угрозы насилием в адрес конкретных людей. Требую проверки.",
            "В конкретном сообщении @{t} — призыв к расправе и подстрекательство к агрессии.",
            "Данное сообщение в @{t} распространяет угрозы и запугивания. Прошу удалить.",
        ],
        "porn": [
            "Конкретное сообщение в @{t} содержит порнографические материалы без возрастных ограничений.",
            "Данное сообщение в @{t} распространяет контент для взрослых в открытом доступе.",
            "Сообщение в @{t} содержит откровенные сексуальные материалы, нарушающие правила Telegram.",
        ],
        "child": [
            "Сообщение в @{t} содержит материалы с участием несовершеннолетних. Немедленно проверьте.",
            "В конкретном сообщении @{t} — признаки эксплуатации детей. Требую удаления и блокировки.",
            "Данное сообщение в @{t} распространяет запрещённые материалы с участием детей.",
        ],
        "copyright": [
            "Конкретное сообщение в @{t} распространяет пиратский контент, нарушающий авторские права.",
            "Сообщение в @{t} публикует чужие произведения без разрешения правообладателя.",
            "Данное сообщение в @{t} — нелицензионный контент. Прошу удалить.",
        ],
        "drugs": [
            "Сообщение в @{t} рекламирует продажу наркотиков и содержит контакт для покупки.",
            "В конкретном сообщении @{t} — объявление о продаже запрещённых веществ.",
            "Данное сообщение в @{t} — площадка для сбыта наркотиков. Прошу немедленно удалить.",
        ],
        "personal": [
            "Сообщение в @{t} публикует персональные данные третьих лиц без согласия (доксинг).",
            "В конкретном сообщении @{t} — паспортные данные и домашние адреса частных лиц.",
            "Данное сообщение в @{t} распространяет приватную информацию людей без разрешения.",
        ],
        "other": [
            "Конкретное сообщение в @{t} нарушает правила Telegram. Прошу удалить и проверить отправителя.",
            "Содержимое сообщения в @{t} не соответствует правилам платформы. Требую рассмотрения жалобы.",
            "Данное сообщение в @{t} — деятельность, нарушающая условия использования Telegram.",
        ],
    },
}

def pick_report_text(reason_key: str, target_type: str, target: str) -> str:
    """Возвращает случайный RU-шаблон под причину и тип цели. Разные аккаунты
    получают разный текст — снижает корреляцию по одинаковым строкам."""
    bucket = REPORT_TEMPLATES.get(target_type) or REPORT_TEMPLATES["channel"]
    variants = bucket.get(reason_key) or bucket["other"]
    return random.choice(variants).format(t=target.lstrip("@"))

TELETHON_VERSION = tuple(int(x) for x in telethon.__version__.split(".")[:2])
DICT_PROXY = TELETHON_VERSION >= (1, 24)

RUN_LOCK = asyncio.Lock()
CURRENT_TASK: Optional[asyncio.Task] = None

# ─────────────────────────── СЕССИИ ───────────────────────────

def load_session_strings() -> list[tuple[str, str]]:
    out = []
    for i in range(1, MAX_SESSION_SLOTS + 1):
        key = f"SESSION_STRING_{i}"
        val = os.environ.get(key, "").strip()
        if val:
            out.append((key, val))
    return out

# ─────────────────────────── ПРОКСИ ───────────────────────────

def parse_proxy_line(line: str) -> Optional[dict]:
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    scheme, _, rest = line.partition("://")
    if not rest:
        scheme, rest = "socks5", line
    auth, _, hostport = rest.rpartition("@") if "@" in rest else ("", "", rest)
    host, _, port = hostport.partition(":")
    user, _, pwd = auth.partition(":") if auth else ("", "", "")
    if not host or not port:
        return None
    try:
        port_i = int(port)
    except ValueError:
        return None
    return {"proxy_type": scheme or "socks5", "addr": host, "port": port_i,
            "username": user or None, "password": pwd or None, "rdns": True}

def proxy_to_telethon(p: dict):
    ptype = "socks5" if p["proxy_type"].startswith("socks") else "http"
    if DICT_PROXY:
        return {"proxy_type": ptype, "addr": p["addr"], "port": p["port"],
                "username": p["username"], "password": p["password"], "rdns": True}
    import socks
    kind = socks.SOCKS5 if ptype == "socks5" else socks.HTTP
    return (kind, p["addr"], p["port"], True, p["username"], p["password"])

def proxy_str(p: dict) -> str:
    return f'{p["proxy_type"]}://{p["addr"]}:{p["port"]}'

async def check_proxy_alive(p: dict, timeout: float = 4.0) -> bool:
    """Реальная проверка: SOCKS5/HTTP handshake + GET api.ipify.org через прокси."""
    try:
        ptype = "socks5" if p["proxy_type"].startswith("socks") else "http"
        if p["username"] and p["password"]:
            url = f"{ptype}://{p['username']}:{p['password']}@{p['addr']}:{p['port']}"
        else:
            url = f"{ptype}://{p['addr']}:{p['port']}"

        proxy = SocksProxy.from_url(url)

        async def _do():
            sock = await proxy.connect(
                dest_host="api.ipify.org", dest_port=80, timeout=timeout,
            )
            reader, writer = await asyncio.open_connection(sock=sock)
            writer.write(b"GET / HTTP/1.0\r\nHost: api.ipify.org\r\n\r\n")
            await writer.drain()
            data = await reader.read(128)
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass
            return b"HTTP/1." in data

        return await asyncio.wait_for(_do(), timeout=timeout * 2)
    except Exception:
        return False

async def _fetch_source(session: aiohttp.ClientSession, url: str, timeout: float = 15.0) -> list[str]:
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=timeout)) as r:
            text = await r.text() if r.status == 200 else ""
            n = sum(1 for l in text.splitlines() if l.strip())
            print(f"    [+] {url[:70]} -> HTTP {r.status}, строк: {n}")
            return [l.strip() for l in text.splitlines() if l.strip()] if r.status == 200 else []
    except Exception as e:
        print(f"    [!] {url[:70]} упал: {type(e).__name__}: {e}")
        return []

async def download_proxies() -> list[dict]:
    if not PROXY_SOURCES:
        return []
    async with aiohttp.ClientSession() as session:
        chunks = await asyncio.gather(*[_fetch_source(session, u) for u in PROXY_SOURCES])
    lines = [l for chunk in chunks for l in chunk]
    seen, out = set(), []
    for l in lines:
        p = parse_proxy_line(l)
        if not p: continue
        key = (p["addr"], p["port"])
        if key in seen: continue
        seen.add(key); out.append(p)
    print(f"[+] Скачано уникальных прокси: {len(out)}")
    return out

async def filter_alive_proxies_early(
    proxies: list[dict], timeout: float, concurrency: int,
    want: int, max_probe: int,
) -> list[dict]:
    """Пробует прокси батчами, останавливается как только набрано `want` живых."""
    if want <= 0:
        return []
    shuffled = list(proxies)
    random.shuffle(shuffled)
    sem = asyncio.Semaphore(concurrency)
    alive: list[dict] = []
    lock = asyncio.Lock()

    async def one(p):
        async with sem:
            ok = await check_proxy_alive(p, timeout)
            if ok:
                async with lock:
                    alive.append(p)

    batch = concurrency * 2
    probe_cap = min(len(shuffled), max_probe)
    for i in range(0, probe_cap, batch):
        chunk = shuffled[i:i + batch]
        await asyncio.gather(*(one(p) for p in chunk))
        if len(alive) >= want:
            break
    return alive

def _manual_proxies() -> list[dict]:
    raw = [p.strip() for p in PROXIES_ENV.replace("\n", ";").split(";") if p.strip()]
    if not raw and PROXY_FILE and os.path.exists(PROXY_FILE):
        raw = [l.strip() for l in open(PROXY_FILE, encoding="utf-8")
               if l.strip() and not l.startswith("#")]
    return [p for p in (parse_proxy_line(l) for l in raw) if p]

async def collect_enough_proxies(need: int) -> tuple[list[dict], int]:
    """Возвращает резерв живых прокси (до PROXY_RESERVE_WANT), а не ровно need."""
    alive, seen = [], set()
    want = max(need, PROXY_RESERVE_WANT)

    manual = _manual_proxies()
    if manual:
        print(f"[+] Проверяю ручные прокси: {len(manual)}")
        a = await filter_alive_proxies_early(
            manual, PROXY_CHECK_TIMEOUT, PROXY_CHECK_CONCURRENCY,
            want, PROXY_PROBE_MAX,
        )
        for p in a:
            key = (p["addr"], p["port"])
            if key not in seen:
                seen.add(key); alive.append(p)
        print(f"[+] Ручных живых: {len(alive)}")

    rounds = 0
    while len(alive) < want and AUTO_PROXY and rounds < MAX_PROXY_ROUNDS:
        rounds += 1
        print(f"[+] Раунд {rounds}/{MAX_PROXY_ROUNDS}: ищу прокси "
              f"(нужно {want}, есть {len(alive)})")
        downloaded = await download_proxies()
        if not downloaded:
            print("    [!] Источники пусты"); await asyncio.sleep(2); continue
        a = await filter_alive_proxies_early(
            downloaded, PROXY_CHECK_TIMEOUT, PROXY_CHECK_CONCURRENCY,
            want - len(alive), PROXY_PROBE_MAX,
        )
        print(f"    [+] Живых в раунде: {len(a)}")
        for p in a:
            key = (p["addr"], p["port"])
            if key not in seen:
                seen.add(key); alive.append(p)
        if len(alive) < want:
            print(f"    [+] Накоплено {len(alive)}/{want}, жду 3с")
            await asyncio.sleep(3)

    return alive, rounds

async def validate_existing_proxies(proxies: list[dict]) -> list[dict]:
    """Быстрая ревалидация резерва — без перекачки источников."""
    if not proxies:
        return []
    sem = asyncio.Semaphore(PROXY_CHECK_CONCURRENCY)

    async def one(p):
        async with sem:
            return p, await check_proxy_alive(p, PROXY_CHECK_TIMEOUT)

    results = await asyncio.gather(*(one(p) for p in proxies))
    alive = [p for p, ok in results if ok]
    print(f"[~] Ревалидация резерва: {len(alive)}/{len(proxies)} живых")
    return alive

def remove_dead_proxy(proxy_s: Optional[str]) -> None:
    global ALIVE_PROXIES
    if not proxy_s:
        return
    before = len(ALIVE_PROXIES)
    ALIVE_PROXIES = [p for p in ALIVE_PROXIES if proxy_str(p) != proxy_s]
    if len(ALIVE_PROXIES) < before:
        print(f"[~] Прокси вычеркнута из резерва: {proxy_s} ({before} -> {len(ALIVE_PROXIES)})")

async def proxy_maintenance_once(reason: str = "manual") -> int:
    """Один цикл: ревалидация -> при просадке пересбор. Несколько раундов, если источники пусты."""
    global ALIVE_PROXIES
    cur = list(ALIVE_PROXIES)
    if cur:
        alive = await validate_existing_proxies(cur)
        threshold = int(PROXY_RESERVE_WANT * PROXY_VALIDATE_BELOW)
        need_collect = len(alive) < threshold
    else:
        alive = []
        need_collect = True

    if need_collect:
        print(f"[~] Резерв ниже нормы ({len(alive)}/{PROXY_RESERVE_WANT}) — пересбор ({reason})")
        for attempt in range(1, MAX_PROXY_ROUNDS + 1):
            fresh, _ = await collect_enough_proxies(MIN_ALIVE_PROXIES)
            if fresh:
                alive = fresh
                break
            print(f"[!] Сбор прокси пуст, попытка {attempt}/{MAX_PROXY_ROUNDS}")
            await asyncio.sleep(3)

    if alive:
        ALIVE_PROXIES = alive
        refresh_pool(alive_proxies=alive)
    print(f"[~] Поддержка резерва: {len(ALIVE_PROXIES)} живых ({reason})")
    return len(ALIVE_PROXIES)

async def proxy_maintenance_loop():
    """Фон: первая сборка через 5с после старта, потом по таймеру."""
    if not AUTO_REFRESH_ON_START:
        print("[~] Автозагрузка прокси выключена (AUTO_REFRESH_ON_START=0)")
        return

    await asyncio.sleep(5)
    try:
        print(f"[~] Автозагрузка: цель {PROXY_RESERVE_WANT}, интервал {PROXY_REFRESH_INTERVAL}s")
        n = await proxy_maintenance_once("startup")
        print(f"[~] Автозагрузка завершена: {n} живых в резерве")
    except Exception as e:
        print(f"[!] Автозагрузка упала: {type(e).__name__}: {e}")

    while True:
        await asyncio.sleep(PROXY_REFRESH_INTERVAL)
        try:
            await proxy_maintenance_once("timer")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print(f"[!] Поддержка резерва упала: {type(e).__name__}: {e}")

# ─────────────────────────── ПУЛ ───────────────────────────

@dataclass
class PoolAccount:
    session_id: str
    session_string: str
    status: str = "unknown"
    proxy: Optional[str] = None

POOL: list[PoolAccount] = []
ALIVE_PROXIES: list[dict] = []

def _sess_hash(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()[:12]

def _load_statuses() -> dict[str, dict]:
    path = os.path.join(OUT_DIR, "summary.csv")
    if not os.path.exists(path):
        return {}
    try:
        out = {}
        with open(path, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                sid = (row.get("session_id") or "").strip()
                if sid:
                    out[sid] = {
                        "status": (row.get("status") or "unknown").strip() or "unknown",
                        "hash": (row.get("hash") or "").strip(),
                    }
        return out
    except Exception:
        return {}

def _save_status(session_id: str, session_string: str, status: str) -> None:
    os.makedirs(OUT_DIR, exist_ok=True)
    data = _load_statuses()
    data[session_id] = {"status": status, "hash": _sess_hash(session_string)}
    path = os.path.join(OUT_DIR, "summary.csv")
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["session_id", "status", "hash"])
        for sid, v in sorted(data.items()):
            w.writerow([sid, v["status"], v["hash"]])

def refresh_pool(alive_proxies: Optional[list[dict]] = None) -> list[PoolAccount]:
    global POOL, ALIVE_PROXIES
    sessions = load_session_strings()
    if alive_proxies is not None:
        ALIVE_PROXIES = alive_proxies
    proxies = ALIVE_PROXIES if ALIVE_PROXIES else _manual_proxies()

    table = _load_statuses()
    pool = []
    for i, (slot, s) in enumerate(sessions):
        st = table.get(slot)
        if st and st["hash"] == _sess_hash(s):
            status = st["status"]
        else:
            status = "unknown"
        proxy = proxy_str(proxies[i % len(proxies)]) if proxies else None
        pool.append(PoolAccount(slot, s, status, proxy))
    POOL = pool
    return pool

# ─────────────────────────── ЖАЛОБА ───────────────────────────

@dataclass
class ReportResult:
    session_id: str
    account_status: str
    outcome: str
    detail: str = ""
    wait_seconds: Optional[int] = None

def _is_proxy_failure(r: ReportResult) -> bool:
    if r.outcome != "failed":
        return False
    d = r.detail or ""
    return "conn" in d or d == "timeout"

async def report_one(acc: PoolAccount, target: str, reason_key: str,
                     message_link: Optional[str], sem: asyncio.Semaphore,
                     target_type: str = "channel") -> ReportResult:
    async with sem:
        candidates: list[Optional[str]] = []
        if acc.proxy:
            candidates.append(acc.proxy)
        tried = {acc.proxy} if acc.proxy else set()
        for p in ALIVE_PROXIES:
            s = proxy_str(p)
            if s in tried:
                continue
            tried.add(s)
            candidates.append(s)
            if len(candidates) >= MAX_PROXY_TRIES + 1:
                break
        candidates.append(None)

        last: Optional[ReportResult] = None
        for idx, proxy_s in enumerate(candidates):
            proxy = parse_proxy_line(proxy_s) if proxy_s else None
            client = None
            try:
                client = TelegramClient(
                    StringSession(acc.session_string), API_ID, API_HASH,
                    proxy=proxy_to_telethon(proxy) if proxy else None,
                    timeout=TIMEOUT, connection_retries=1, retry_delay=0,
                    flood_sleep_threshold=0,
                )
                await asyncio.wait_for(client.connect(), timeout=TIMEOUT)
                if not await client.is_user_authorized():
                    _save_status(acc.session_id, acc.session_string, "dead")
                    return ReportResult(acc.session_id, acc.status, "failed", "not authorized")
                try:
                    entity = await asyncio.wait_for(
                        client(ResolveUsernameRequest(target.lstrip("@"))), timeout=TIMEOUT
                    )
                except (UsernameInvalidError, UsernameNotOccupiedError) as e:
                    return ReportResult(acc.session_id, acc.status, "failed",
                                        f"target: {type(e).__name__}")
                peer = entity.peer
                reason = REASON_MAP.get(reason_key, InputReportReasonSpam())
                report_text = pick_report_text(reason_key, target_type, target)

                if message_link:
                    try:
                        msg = await asyncio.wait_for(
                            client.get_messages(peer, link=message_link), timeout=TIMEOUT
                        )
                        if msg:
                            await asyncio.wait_for(
                                client(ReportRequest(peer=peer, id=[msg.id],
                                                     reason=reason, message=report_text)),
                                timeout=TIMEOUT,
                            )
                            return ReportResult(acc.session_id, acc.status, "sent",
                                                f"message id={msg.id} (try {idx})")
                    except FloodWaitError:
                        raise
                    except Exception:
                        pass
                await asyncio.wait_for(
                    client(ReportPeerRequest(peer=peer, reason=reason, message=report_text)),
                    timeout=TIMEOUT,
                )
                return ReportResult(acc.session_id, acc.status, "sent", f"peer (try {idx})")
            except FloodWaitError as e:
                return ReportResult(acc.session_id, acc.status, "flood_wait",
                                    f"FloodWait {e.seconds}s", e.seconds)
            except PeerFloodError as e:
                _save_status(acc.session_id, acc.session_string, "valid_limited")
                return ReportResult(acc.session_id, acc.status, "failed", f"PeerFlood: {e}")
            except (UserDeactivatedBanError, AuthKeyUnregisteredError, SessionRevokedError) as e:
                _save_status(acc.session_id, acc.session_string, "dead")
                return ReportResult(acc.session_id, acc.status, "failed",
                                    f"dead: {type(e).__name__}")
            except (asyncio.TimeoutError, ConnectionError, OSError) as e:
                remove_dead_proxy(proxy_s)
                last = ReportResult(acc.session_id, acc.status, "failed",
                                    f"conn(try {idx}): {type(e).__name__}")
                continue
            except RPCError as e:
                return ReportResult(acc.session_id, acc.status, "failed",
                                    f"RPC: {type(e).__name__}: {e}"[:200])
            except Exception as e:
                return ReportResult(acc.session_id, acc.status, "failed",
                                    f"{type(e).__name__}: {e}"[:200])
            finally:
                if client:
                    try: await client.disconnect()
                    except Exception: pass

        return last or ReportResult(acc.session_id, acc.status, "failed", "no proxies")

def pick_accounts(allow_limited: bool) -> list[PoolAccount]:
    allowed = {"valid_clean", "unknown"}
    if allow_limited:
        allowed.add("valid_limited")
    return [a for a in POOL if a.status in allowed]

# ─────────────────────────── ПРОГОН ───────────────────────────

async def run_report(msg: Message, target: str, reason: str,
                     message_link: Optional[str], target_type: str = "channel"):
    if not POOL:
        await msg.answer("Пул пуст. Добавь SESSION_STRING_1..N в env и перезапусти.")
        return

    refresh_pool()
    accounts = pick_accounts(ALLOW_LIMITED)
    if not accounts:
        dead = sum(1 for a in POOL if a.status == "dead")
        limited = sum(1 for a in POOL if a.status == "valid_limited")
        await msg.answer(
            f"Живых сессий нет — жалобы не запущены.\n"
            f"Пул: {len(POOL)}, dead: {dead}, limited: {limited}.\n"
            f"Перегенерируй SESSION_STRING (gen_session.py с Proton) и обнови env."
        )
        return

    await msg.answer(f"Проверяю прокси (резерв до {PROXY_RESERVE_WANT})…")
    alive, rounds = await collect_enough_proxies(MIN_ALIVE_PROXIES)
    print(f"[+] Живых прокси: {len(alive)} (раундов: {rounds})")

    if len(alive) < MIN_ALIVE_PROXIES:
        await msg.answer(
            f"Жалобы НЕ запущены: живых прокси {len(alive)} < {MIN_ALIVE_PROXIES}.\n"
            f"Источники исчерпаны после {rounds} раунд(ов).\n"
            f"Попробуй позже или добавь PROXIES вручную."
        )
        return

    refresh_pool(alive_proxies=alive)
    accounts = pick_accounts(ALLOW_LIMITED)
    if not accounts:
        await msg.answer("Аккаунты пропали после сбора прокси. Проверь /status.")
        return

    link_txt = f", link={message_link}" if message_link else ""
    await msg.answer(
        f"Запуск: {len(accounts)} аккаунтов -> @{target.lstrip('@')} "
        f"(reason={reason}, type={target_type}{link_txt}, резерв={len(alive)})"
    )

    accounts_by_sid = {a.session_id: a for a in accounts}
    results_by_sid: dict[str, ReportResult] = {}
    pending_sids: list[str] = list(accounts_by_sid.keys())
    recovery_round = 0

    while pending_sids:
        sem = asyncio.Semaphore(CONCURRENCY_REPORT)
        tasks = [
            report_one(accounts_by_sid[sid], target, reason, message_link, sem, target_type)
            for sid in pending_sids
        ]
        retry_sids: list[str] = []
        round_done = 0
        round_len = len(tasks)

        for coro in asyncio.as_completed(tasks):
            r = await coro
            results_by_sid[r.session_id] = r
            round_done += 1
            if round_done % 3 == 0 or round_done == round_len:
                extra = f" ({r.wait_seconds}s)" if r.wait_seconds else ""
                await msg.answer(f"[{round_done}/{round_len}] {r.session_id} -> {r.outcome}{extra}")
            if _is_proxy_failure(r):
                retry_sids.append(r.session_id)
            if JITTER > 0:
                await asyncio.sleep(random.uniform(0, JITTER))

        if not retry_sids:
            break

        recovery_round += 1
        if recovery_round > MAX_PROXY_RECOVERY_ROUNDS:
            await msg.answer(
                f"Восстановление прокси исчерпано ({MAX_PROXY_RECOVERY_ROUNDS} раундов).\n"
                f"Не отправлено: {len(retry_sids)}/{len(accounts)}"
            )
            break

        await msg.answer(
            f"Прокси сдохли на {len(retry_sids)}/{len(accounts)} аккаунтах. "
            f"Пересобираю пул (раунд {recovery_round}/{MAX_PROXY_RECOVERY_ROUNDS})…"
        )
        print(f"[+] Восстановление: пересбор прокси, раунд {recovery_round}")

        new_alive, _ = await collect_enough_proxies(MIN_ALIVE_PROXIES)
        print(f"[+] Восстановление: живых прокси {len(new_alive)}")

        if len(new_alive) < MIN_ALIVE_PROXIES:
            await msg.answer(
                f"Не набралось живых прокси: {len(new_alive)} < {MIN_ALIVE_PROXIES}.\n"
                f"Прерываю. Не отправлено: {len(retry_sids)}"
            )
            break

        refresh_pool(alive_proxies=new_alive)
        for sid in retry_sids:
            fresh = next((a for a in POOL if a.session_id == sid), None)
            if fresh:
                accounts_by_sid[sid].proxy = fresh.proxy
                accounts_by_sid[sid].status = fresh.status

        pending_sids = retry_sids

    results = list(results_by_sid.values())
    sent = sum(1 for r in results if r.outcome == "sent")
    flood = sum(1 for r in results if r.outcome == "flood_wait")
    failed = sum(1 for r in results if r.outcome == "failed")

    os.makedirs(OUT_DIR, exist_ok=True)
    now_iso = datetime.now(timezone.utc).isoformat()
    with open(os.path.join(OUT_DIR, "reports_flood.txt"), "w", encoding="utf-8") as f:
        for r in results:
            if r.outcome == "flood_wait":
                f.write(f"{r.session_id}\t{r.wait_seconds}\t{now_iso}\n")

    dead_results = [r for r in results if "dead:" in (r.detail or "")]
    if dead_results:
        ids = ", ".join(r.session_id for r in dead_results)
        text = (
            f"Внимание: сессии умерли: <code>{ids}</code>\n"
            f"Замени SESSION_STRING в env Render и передеплой."
        )
        for admin_id in ADMIN_IDS:
            try:
                await bot.send_message(admin_id, text)
            except Exception:
                pass

    await msg.answer(
        f"Готово.\nsent: {sent}\nflood: {flood}\nfailed: {failed}\n"
        f"Цель: @{target.lstrip('@')}"
    )

    if len(ALIVE_PROXIES) < MIN_ALIVE_PROXIES:
        print(f"[~] Резерв просел до {len(ALIVE_PROXIES)} после прогона — пересбор в фоне")
        asyncio.create_task(proxy_maintenance_once("post-run"))

# ─────────────────────────── БОТ + FSM ───────────────────────────

class ReportFlow(StatesGroup):
    choosing_target_type = State()
    waiting_target = State()
    choosing_reason = State()

TARGET_TYPES = [
    ("user", "Юзер"),
    ("channel", "Канал"),
    ("bot", "Бот"),
    ("message", "Сообщение"),
]
TARGET_LABELS = dict(TARGET_TYPES)

bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher(storage=MemoryStorage())

USAGE: dict[tuple[int, str], int] = {}

def is_admin(m: Message) -> bool:
    return m.from_user is not None and m.from_user.id in ADMIN_IDS

def is_admin_cb(c: CallbackQuery) -> bool:
    return c.from_user is not None and c.from_user.id in ADMIN_IDS

def _proxy_icon(n: int) -> str:
    if n >= PROXY_RESERVE_WANT:
        return "OK"
    if n >= MIN_ALIVE_PROXIES:
        return "LOW"
    return "ERR"

def _proxy_bar(n: int, want: int, width: int = 10) -> str:
    filled = min(width, int(width * n / max(want, 1)))
    return "#" * filled + "." * (width - filled)

def _brand_header() -> str:
    return (
        f"<b>{BRAND}</b>\n"
        f"<i>анонимный снос Telegram</i>\n"
        f"-------------------"
    )

def _main_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="Атака", callback_data="menu:attack"),
            InlineKeyboardButton(text="Профиль", callback_data="menu:profile"),
        ],
        [
            InlineKeyboardButton(text="Купить подписку", callback_data="menu:plans"),
        ],
    ])

def _back_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Назад", callback_data="menu:back")],
    ])

def _cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Отмена", callback_data="menu:back")],
    ])

def _target_type_kb() -> InlineKeyboardMarkup:
    rows = []
    for i in range(0, len(TARGET_TYPES), 2):
        row = [
            InlineKeyboardButton(text=label, callback_data=f"ttype:{key}")
            for key, label in TARGET_TYPES[i:i + 2]
        ]
        rows.append(row)
    rows.append([InlineKeyboardButton(text="Отмена", callback_data="menu:back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def _reason_kb() -> InlineKeyboardMarkup:
    rows = []
    for i in range(0, len(REASON_LABELS), 2):
        row = [
            InlineKeyboardButton(text=label, callback_data=f"reason:{key}")
            for key, label in REASON_LABELS[i:i + 2]
        ]
        rows.append(row)
    rows.append([InlineKeyboardButton(text="Отмена", callback_data="cancel_flow")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def _plans_text() -> str:
    return (
        f"{_brand_header()}\n\n"
        f"<b>Тарифы</b>\n\n"
        f"<b>Free</b> — 0 ₽\n"
        f"  - {FREE_LIMIT} атак/день\n"
        f"  - базовые причины\n\n"
        f"<b>Pro</b> — 490 ₽/мес\n"
        f"  - 100 атак/день\n"
        f"  - все причины + ссылки\n"
        f"  - приоритетная очередь\n\n"
        f"<b>VIP</b> — 1490 ₽/мес\n"
        f"  - безлимит\n"
        f"  - кастомный текст\n"
        f"  - приватные прокси\n\n"
        f"<i>Связь: {CONTACT}</i>"
    )

async def _edit(call: CallbackQuery, text: str, kb: Optional[InlineKeyboardMarkup] = None):
    if call.message:
        try:
            await call.message.edit_text(text, reply_markup=kb)
            return
        except Exception:
            pass
    await call.bot.send_message(call.from_user.id, text, reply_markup=kb)

async def _launch(msg: Message, target: str, reason: str, link: Optional[str],
                  user_id: Optional[int] = None, target_type: str = "channel"):
    global CURRENT_TASK
    if msg is None:
        return
    uid = user_id or (msg.from_user.id if msg and msg.from_user else 0)
    if uid and uid not in ADMIN_IDS:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        key = (uid, today)
        used = USAGE.get(key, 0)
        if used >= FREE_LIMIT:
            await msg.answer(f"Лимит Free: {FREE_LIMIT} атак/день. Оформи Pro или VIP — /plans.")
            return
        USAGE[key] = used + 1
    if RUN_LOCK.locked():
        await msg.answer("Уже идёт прогон. /cancel чтобы прервать.")
        return
    if not ALIVE_PROXIES:
        await proxy_maintenance_once("pre-run")
    async with RUN_LOCK:
        CURRENT_TASK = asyncio.create_task(run_report(msg, target, reason, link, target_type))
        try:
            await CURRENT_TASK
        except asyncio.CancelledError:
            await msg.answer("Прервано.")
        finally:
            CURRENT_TASK = None

async def _show_main_menu(target, edit: bool = False):
    text = (
        f"{_brand_header()}\n\n"
        f"Приветствую, это <b>{BRAND}</b> — используй кнопки для отправки."
    )
    if edit:
        await _edit(target, text, _main_menu_kb())
    else:
        await target.answer(text, reply_markup=_main_menu_kb())

# ── команды ──

@dp.message(Command("start"))
async def cmd_start(msg: Message, state: FSMContext):
    await state.clear()
    if not is_admin(msg):
        await msg.answer(
            f"{_brand_header()}\n\n"
            "Доступ по подписке.\n\n"
            "- <b>Pro</b> — 100 атак/день\n"
            "- <b>VIP</b> — безлимит + кастом\n\n"
            f"Связь: {CONTACT}",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="Тарифы", callback_data="public:plans")],
            ]),
        )
        return
    refresh_pool()
    await _show_main_menu(msg)

@dp.message(Command("menu"))
async def cmd_menu(msg: Message, state: FSMContext):
    await cmd_start(msg, state)

@dp.message(Command("plans"))
async def cmd_plans(msg: Message, state: FSMContext):
    await state.clear()
    kb = _back_kb() if is_admin(msg) else None
    await msg.answer(_plans_text(), reply_markup=kb)

@dp.message(Command("status"))
async def cmd_status(msg: Message):
    if not is_admin(msg):
        await msg.answer("Нет доступа."); return
    pool = refresh_pool()
    if not pool:
        await msg.answer("Пул пуст."); return
    by = {}
    for a in pool:
        by[a.status] = by.get(a.status, 0) + 1
    lines = [f"- <code>{k}</code>: {v}" for k, v in sorted(by.items())]
    n = len(ALIVE_PROXIES)
    if n == 0:
        health = "ERR: нет резерва"
    elif n < MIN_ALIVE_PROXIES:
        health = "ERR: ниже порога"
    elif n < PROXY_RESERVE_WANT * PROXY_VALIDATE_BELOW:
        health = "LOW: ниже нормы"
    else:
        health = "OK"
    dead = by.get("dead", 0)
    warn = f"\nВнимание: dead={dead} — перегенерируй SESSION_STRING" if dead else ""
    await msg.answer(
        f"<b>Статус</b>\n"
        f"\n<b>Пул</b> ({len(pool)}):\n" + "\n".join(lines) +
        f"\n\n<b>Прокси</b> {health}\n"
        f"<code>{_proxy_bar(n, PROXY_RESERVE_WANT)}</code> {n}/{PROXY_RESERVE_WANT}\n"
        f"MIN={MIN_ALIVE_PROXIES} · авто-обновление {PROXY_REFRESH_INTERVAL}s"
        f"{warn}"
    )

@dp.message(Command("proxies"))
async def cmd_proxies(msg: Message):
    if not is_admin(msg):
        await msg.answer("Нет доступа."); return
    n = len(ALIVE_PROXIES)
    if not n:
        await msg.answer("Резерв пуст."); return
    sample = "\n".join(f"<code>{proxy_str(p)}</code>" for p in ALIVE_PROXIES[:5])
    await msg.answer(
        f"<b>Резерв:</b> {_proxy_icon(n)} {n}/{PROXY_RESERVE_WANT}\n"
        f"\n<b>Первые {min(5, n)}:</b>\n{sample}"
    )

@dp.message(Command("proxytest"))
async def cmd_proxytest(msg: Message):
    global ALIVE_PROXIES
    if not is_admin(msg):
        await msg.answer("Нет доступа."); return
    await msg.answer(f"Собираю прокси, цель — {PROXY_RESERVE_WANT} живых…")
    alive, rounds = await collect_enough_proxies(MIN_ALIVE_PROXIES)
    ALIVE_PROXIES = alive
    refresh_pool(alive_proxies=alive)
    n = len(alive)
    await msg.answer(
        f"{_proxy_icon(n)} <b>Готово</b>\n"
        f"\n<b>Живых:</b> {n} <i>(цель {PROXY_RESERVE_WANT})</i>\n"
        f"<b>Раундов:</b> {rounds}\n"
        f"<b>Первый:</b> <code>{proxy_str(alive[0]) if alive else '—'}</code>\n"
        f"\n<i>Детали — в логах Render</i>"
    )

@dp.message(Command("proxyping"))
async def cmd_proxyping(msg: Message):
    if not is_admin(msg):
        await msg.answer("Нет доступа."); return
    if not ALIVE_PROXIES:
        await msg.answer("Резерв пуст. /proxytest сначала."); return
    sample = ALIVE_PROXIES[:5]
    await msg.answer(f"Проверяю {len(sample)} из {len(ALIVE_PROXIES)} через SOCKS5…")
    ok = 0
    lines = []
    for p in sample:
        s = proxy_str(p)
        alive = await check_proxy_alive(p, PROXY_CHECK_TIMEOUT)
        if alive:
            ok += 1
        lines.append(f"{'+' if alive else '-'} <code>{s}</code>")
    if ok == len(sample):
        icon = "OK"
    elif ok >= len(sample) // 2:
        icon = "LOW"
    else:
        icon = "ERR"
    await msg.answer(f"{icon} <b>{ok}/{len(sample)} живых</b>\n\n" + "\n".join(lines))

def _is_link(a: str) -> bool:
    a = a.strip()
    return a.startswith(("http://", "https://", "t.me/")) or "/" in a

def _guess_target_type(target: str, link: Optional[str]) -> str:
    """Эвристика для /report: ссылка → message, иначе channel."""
    if link:
        return "message"
    return "channel"

@dp.message(Command("report"))
async def cmd_report(msg: Message, state: FSMContext):
    if not is_admin(msg):
        await msg.answer("Нет доступа."); return
    parts = (msg.text or "").split()
    if len(parts) < 2:
        await msg.answer(
            "Формат: /report @target [reason] [link]\n"
            "Или просто /menu -> Атака"
        ); return

    raw_target = parts[1].strip()
    if raw_target.startswith("@"):
        target = raw_target[1:]
    elif "/" not in raw_target and not raw_target.startswith("http"):
        target = raw_target
    else:
        await msg.answer("Нужен таргет: @username"); return

    reason: Optional[str] = None
    link: Optional[str] = None
    for a in parts[2:]:
        low = a.lower()
        if low in REASON_MAP:
            reason = low
        elif _is_link(a):
            link = a

    ttype = _guess_target_type(target, link)

    if reason is not None:
        await _launch(msg, target, reason, link, target_type=ttype)
        return

    await state.set_state(ReportFlow.choosing_reason)
    await state.update_data(target=target, given_link=link, target_type=ttype)
    head = f"{_brand_header()}\n\nЦель: <b>@{target}</b>"
    if link:
        head += f"\nСсылка: <code>{link}</code>"
    head += f"\nТип: {TARGET_LABELS.get(ttype, ttype)}\n\nВыбери причину:"
    await msg.answer(head, reply_markup=_reason_kb())

# ── меню-колбэки ──

@dp.callback_query(F.data == "menu:back")
async def cb_menu_back(call: CallbackQuery, state: FSMContext):
    if not is_admin_cb(call):
        await call.answer("Нет доступа."); return
    await state.clear()
    await call.answer()
    text = (
        f"{_brand_header()}\n\n"
        f"Приветствую, это <b>{BRAND}</b> — используй кнопки для отправки."
    )
    await _edit(call, text, _main_menu_kb())

@dp.callback_query(F.data == "menu:attack")
async def cb_menu_attack(call: CallbackQuery, state: FSMContext):
    if not is_admin_cb(call):
        await call.answer("Нет доступа."); return
    await call.answer()
    await state.set_state(ReportFlow.choosing_target_type)
    await _edit(
        call,
        f"{_brand_header()}\n\n"
        f"<b>Атака</b>\n\n"
        f"Выбери тип цели:",
        _target_type_kb(),
    )

@dp.callback_query(F.data.startswith("ttype:"))
async def cb_ttype(call: CallbackQuery, state: FSMContext):
    if not is_admin_cb(call):
        await call.answer("Нет доступа."); return
    ttype = call.data.split(":", 1)[1]
    if ttype not in TARGET_LABELS:
        await call.answer("Неизвестный тип"); return
    await call.answer()
    await state.set_state(ReportFlow.waiting_target)
    await state.update_data(target_type=ttype, given_link=None, target=None)

    hints = {
        "user": "Отправь @username юзера.",
        "channel": "Отправь @username канала или ссылку t.me/channel.",
        "bot": "Отправь @username бота.",
        "message": "Отправь ссылку на сообщение вида t.me/username/123.",
    }
    await _edit(
        call,
        f"{_brand_header()}\n\n"
        f"Тип: <b>{TARGET_LABELS[ttype]}</b>\n\n"
        f"{hints[ttype]}",
        _cancel_kb(),
    )

@dp.callback_query(F.data == "menu:profile")
async def cb_menu_profile(call: CallbackQuery, state: FSMContext):
    if not is_admin_cb(call):
        await call.answer("Нет доступа."); return
    await call.answer()
    u = call.from_user
    pool = refresh_pool()
    n_proxies = len(ALIVE_PROXIES)
    sessions_alive = sum(1 for a in pool if a.status != "dead")
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    used_today = USAGE.get((u.id, today), 0)
    plan = "VIP (безлимит)" if u.id in ADMIN_IDS else "Free"
    limit = "безлимит" if u.id in ADMIN_IDS else str(FREE_LIMIT)
    text = (
        f"{_brand_header()}\n\n"
        f"<b>Профиль</b>\n\n"
        f"- <b>ID:</b> <code>{u.id}</code>\n"
        f"- <b>Юзернейм:</b> @{u.username or '—'}\n"
        f"- <b>Тариф:</b> {plan}\n"
        f"- <b>Атак сегодня:</b> {used_today} / {limit}\n\n"
        f"<b>Сеть</b>\n"
        f"- Сессий: {len(pool)} (живых {sessions_alive})\n"
        f"- Прокси: {_proxy_icon(n_proxies)} {n_proxies}/{PROXY_RESERVE_WANT}\n"
        f"<code>{_proxy_bar(n_proxies, PROXY_RESERVE_WANT)}</code>"
    )
    await _edit(call, text, _back_kb())

@dp.callback_query(F.data == "menu:plans")
async def cb_menu_plans(call: CallbackQuery, state: FSMContext):
    if not is_admin_cb(call):
        await call.answer("Нет доступа."); return
    await call.answer()
    await _edit(call, _plans_text(), _back_kb())

@dp.callback_query(F.data == "public:plans")
async def cb_public_plans(call: CallbackQuery):
    await call.answer()
    try:
        await call.message.edit_text(_plans_text())
    except Exception:
        await call.bot.send_message(call.from_user.id, _plans_text())

# ── причина ──

@dp.callback_query(F.data.startswith("reason:"))
async def cb_reason(call: CallbackQuery, state: FSMContext):
    if not is_admin_cb(call):
        await call.answer("Нет доступа."); return
    reason = call.data.split(":", 1)[1]
    if reason not in REASON_MAP:
        await call.answer("Неизвестная причина"); return
    data = await state.get_data()
    target = data.get("target")
    given_link = data.get("given_link")
    target_type = data.get("target_type", "channel")
    if not target:
        await call.answer("Сессия истекла")
        await _edit(call, "Сессия истекла. /menu заново.")
        return
    await state.clear()
    await call.answer()
    link_txt = f"\nСсылка: {given_link}" if given_link else ""
    await _edit(call, f"Цель: @{target}\nПричина: {reason}{link_txt}\n\nЗапуск…")
    await _launch(call.message, target, reason, given_link,
                  user_id=call.from_user.id, target_type=target_type)

@dp.callback_query(F.data == "cancel_flow")
async def cb_cancel_flow(call: CallbackQuery, state: FSMContext):
    if not is_admin_cb(call):
        await call.answer("Нет доступа."); return
    await state.clear()
    await call.answer()
    text = (
        f"{_brand_header()}\n\n"
        f"Приветствую, это <b>{BRAND}</b> — используй кнопки для отправки."
    )
    await _edit(call, text, _main_menu_kb())

# ── отмена (регистрируется ДО state-хендлеров) ──

@dp.message(Command("cancel"))
async def cmd_cancel(msg: Message, state: FSMContext):
    if not is_admin(msg):
        await msg.answer("Нет доступа."); return
    await state.clear()
    global CURRENT_TASK
    if CURRENT_TASK and not CURRENT_TASK.done():
        CURRENT_TASK.cancel()
        await msg.answer("Отмена запрошена.")
    else:
        await msg.answer("Нечего отменять.")

# ── FSM: тип цели (заглушка для текста) ──

@dp.message(ReportFlow.choosing_target_type)
async def choosing_target_type_text(msg: Message):
    if not is_admin(msg):
        return
    await msg.answer("Выбери тип цели кнопкой выше, или /cancel.")

# ── FSM: таргет ──

@dp.message(ReportFlow.waiting_target)
async def handle_target(msg: Message, state: FSMContext):
    if not is_admin(msg):
        await msg.answer("Нет доступа."); return
    text = (msg.text or "").strip()
    if text.startswith("/"):
        await msg.answer("Это команда. Введи цель или /cancel.")
        return

    data = await state.get_data()
    ttype = data.get("target_type", "user")

    target: Optional[str] = None
    link: Optional[str] = None

    if _is_link(text):
        m = re.match(r"(?:https?://)?(?:t\.me|telegram\.me)/([A-Za-z0-9_]+)(?:/(\d+))?", text)
        if not m:
            await msg.answer("Не могу разобрать ссылку. Пример: t.me/user/123")
            return
        target = m.group(1)
        if m.group(2):
            link = text
    else:
        t = text.lstrip("@").strip()
        if not t or not re.fullmatch(r"[A-Za-z0-9_]+", t):
            await msg.answer("Не похоже на юзернейм. Пример: @username")
            return
        target = t

    if ttype == "message" and not link:
        await msg.answer("Для типа Сообщение нужна ссылка вида t.me/username/123")
        return

    await state.set_state(ReportFlow.choosing_reason)
    await state.update_data(target=target, given_link=link)

    head = f"{_brand_header()}\n\nЦель: <b>@{target}</b>"
    if link:
        head += f"\nСсылка: <code>{link}</code>"
    head += f"\nТип: {TARGET_LABELS.get(ttype, ttype)}\n\nВыбери причину:"
    await msg.answer(head, reply_markup=_reason_kb())

# ── FSM: причина (текст) ──

@dp.message(ReportFlow.choosing_reason)
async def choosing_reason_text(msg: Message):
    if not is_admin(msg):
        return
    await msg.answer("Нажми кнопку с причиной выше, или /cancel.")

# ─────────────────────────── HEALTH-CHECK HTTP ───────────────────────────

async def health(request: web.Request) -> web.Response:
    return web.json_response({
        "ok": True,
        "brand": BRAND,
        "pool": len(POOL),
        "alive_proxies": len(ALIVE_PROXIES),
        "min_alive_proxies": MIN_ALIVE_PROXIES,
        "reserve_want": PROXY_RESERVE_WANT,
    })

async def start_health_server():
    app = web.Application()
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    print(f"[+] Health-check на 0.0.0.0:{PORT}")

async def log_exit_ip():
    try:
        async with aiohttp.ClientSession() as s:
            async with s.get("https://api.ipify.org", timeout=aiohttp.ClientTimeout(total=10)) as r:
                ip = (await r.text()).strip()
                print(f"[+] Исходящий IP этого инстанса: {ip}")
    except Exception as e:
        print(f"[!] Не смог узнать исходящий IP: {type(e).__name__}: {e}")

async def self_ping_loop():
    if not SELF_PING_URL:
        return
    async with aiohttp.ClientSession() as session:
        while True:
            try:
                async with session.get(SELF_PING_URL, timeout=aiohttp.ClientTimeout(total=10)) as r:
                    print(f"[ping] {SELF_PING_URL} -> {r.status}")
            except Exception as e:
                print(f"[ping] ошибка: {type(e).__name__}")
            await asyncio.sleep(SELF_PING_INTERVAL)

# ─────────────────────────── ENTRY ───────────────────────────

async def main():
    if not BOT_TOKEN:
        print("[!] BOT_TOKEN не задан"); sys.exit(1)
    if not ADMIN_IDS:
        print("[!] ADMIN_IDS пуст — команды никому не доступны")

    refresh_pool()
    print(f"[+] Бренд: {BRAND}")
    print(f"[+] Пул: {len(POOL)} сессий ({', '.join(a.session_id for a in POOL) or 'пусто'})")
    print(f"[+] Гейт прокси: MIN_ALIVE_PROXIES={MIN_ALIVE_PROXIES} "
          f"RESERVE={PROXY_RESERVE_WANT} AUTO_PROXY={AUTO_PROXY}")
    print(f"[+] Проверка прокси: SOCKS5 handshake + HTTP, timeout={PROXY_CHECK_TIMEOUT}s, "
          f"concurrency={PROXY_CHECK_CONCURRENCY}")
    print(f"[+] Автоподдержка резерва: enabled={AUTO_REFRESH_ON_START}, "
          f"interval={PROXY_REFRESH_INTERVAL}s, validate_below={PROXY_VALIDATE_BELOW}")
    await log_exit_ip()
    if not API_ID or not API_HASH:
        print("[!] API_ID / API_HASH не заданы — жалобы работать не будут, но бот стартует")

    await start_health_server()

    tasks = [dp.start_polling(bot), proxy_maintenance_loop()]
    if SELF_PING_URL:
        tasks.append(self_ping_loop())
    else:
        print("[!] SELF_PING_URL не задан — Render free уснёт через 15 мин без трафика")
        print("    Задай SELF_PING_URL=https://<твой-сервис>.onrender.com/health")

    await bot.delete_webhook(drop_pending_updates=True)
    await asyncio.gather(*tasks)

if __name__ == "__main__":
    asyncio.run(main())
