# reporter.py
# Python 3.9+
# Требуется: telethon, aiohttp
# Сессии: SESSION_STRING_1..SESSION_STRING_N в env + API_ID/API_HASH

import os
import re
import asyncio
import random
import logging
from dataclasses import dataclass
from typing import Optional

from telethon import TelegramClient, functions, types, errors
from telethon.sessions import StringSession

import ai_texts

CONCURRENCY_LIMIT = int(os.environ.get("CONCURRENCY_LIMIT", "5"))
MAX_SESSION_SLOTS = int(os.environ.get("MAX_SESSION_SLOTS", "20"))
API_ID = int(os.environ.get("API_ID", "0"))
API_HASH = os.environ.get("API_HASH", "")

SCENARIOS = {
    "bot_pers": {
        "reports": [{"reason": "personal_details", "text": "default"}],
        "texts": [
            "Бот-доксинг: массовый сбор и распространение паспортных данных, СНИЛС, ИНН, адресов, номеров авто и соцсетей. Прямое нарушение ст.137 УК РФ (нарушение неприкосновенности частной жизни), ФЗ-152. Требую немедленной блокировки.",
            "Обнаружен бот для доксинга. Незаконно собирает и распространяет персональные данные: паспорта, СНИЛС, ИНН, прописку. Нарушение ст.137 УК РФ и ФЗ-152. Прошу заблокировать.",
            "Данный бот занимается пробивом и доксингом. Слив баз данных паспортов, номеров телефонов и авто. Нарушает законодательство о персональных данных (ФЗ-152) и ст.137 УК РФ. Заблокируйте пожалуйста.",
            "Жалоба на бота-доксера. Внутри бота распространяются украденные данные (СНИЛС, ИНН, адреса). Это прямое нарушение приватности и 152-ФЗ. Требую оперативной блокировки.",
            "Бот нарушает неприкосновенность частной жизни. Массовый сбор паспортных данных, номеров авто и адресов через взломанные базы. Ст. 137 УК РФ. Прошу удалить данного бота.",
            "Этот бот сливает личные данные граждан РФ (паспорта, СНИЛС, ИНН, соцсети). Нарушение закона о персональных данных. Требую заблокировать доступ к боту.",
            "Данный бот распространяет персональные данные пользователей, включая ИНН, СНИЛС, паспортные данные, адреса проживания и номера телефонов. Прошу провести проверку и незамедлительно заблокировать этого бота.",
            "Бот предоставляет незаконный доступ к базам данных МВД и ФМС. Выдает паспортные данные, прописку и контакты граждан по номеру телефона. Это грубое нарушение закона о приватности. Требую блокировки!",
            "Данный сервис создан для незаконного пробива граждан. Внутри бота можно получить полное досье на человека (СНИЛС, ИНН, адрес, авто). Нарушение ст. 137 УК РФ и ФЗ-152. Прошу заблокировать.",
            "Обнаружен бот для торговли украденными персональными данными. В базе содержатся номера телефонов, паспорта и адреса россиян. Это нарушает правила Telegram и законодательство РФ. Прошу принять меры."
        ]
    },
    "bot_pav": {
        "reports": [{"reason": "illegal_goods", "text": "default"}],
        "texts": [
            "Drug use promotion - mephedrone. Bot openly writes about injecting mephedrone. Violates Telegram rules against illegal drugs. Delete the bot.",
            "This bot is a drug store. It sells illegal narcotics and psychoactive substances. Violates Telegram's Terms of Service. Please block it.",
            "Bot promotes and distributes illegal drugs. Contains price lists and instructions for drug use. Serious violation of platform rules. Ban required.",
            "This bot sells prohibited substances. Openly advertises narcotics and provides payment details. Violates Telegram rules and international laws. Please remove.",
            "Drug dealing bot. Facilitates the illegal sale of narcotics. Violates Telegram's Terms of Service regarding illegal goods. Please ban.",
            "This bot is used for selling illegal drugs (cannabis, mephedrone, etc.). Openly promotes drug use. Please block this bot immediately.",
            "Bot for purchasing narcotics. Provides a catalog of illegal substances and delivery methods. Violates Telegram rules against drug distribution. Delete it.",
            "This bot distributes illegal substances and promotes drug addiction. Violates Telegram's Terms of Service. Please investigate and ban this bot.",
            "Narcotics shop bot. Sells illegal drugs and psychoactive substances. This is a direct violation of Telegram rules. Please block.",
            "Bot facilitating drug sales and promoting illegal substance use. Violates platform guidelines and laws. Requesting immediate ban of this bot."
        ]
    },
    "bot_cp": {
        "reports": [
            {"reason": "child_abuse", "text": "Hello, this bot is violating Telegram's rules by selling illegal sexual services (child pornography). Please block their bot"},
            {"reason": "child_abuse", "text": "Здравствуйте поддержка телегамм, данный бот продает порнографический контент с участием несовершеннолетних лиц, нужна немедленная блокировка"}
        ]
    },
    "channel_pers": {
        "reports": [{"reason": "personal_details", "text": "default"}],
        "texts": [
            "Этот канал публикует утекшие личные данные, в том числе: номера телефонов, полные имена, адреса, информацию о родственниках, украденные учетные данные, адреса электронной почты, документы, личные изображения и многое другое. Пожалуйста, удалите этот канал за нарушение TOS Telegram.",
            "Обнаружен канал для доксинга. Публикуются персональные данные граждан: паспорта, СНИЛС, ИНН, прописка и номера авто. Это прямое нарушение приватности и ФЗ-152. Прошу заблокировать канал.",
            "Данный канал распространяет базы данных с личной информацией. В открытом доступе находятся телефоны, адреса и паспортные данные. Нарушение правил Telegram и законодательства. Требую удаления.",
            "Жалоба на канал с утечками. Здесь сливают персональные данные, включая ФИО, даты рождения и адреса проживания. Это нарушает право на неприкосновенность частной жизни (ст. 137 УК РФ). Заблокируйте.",
            "Канал торгует персональными данными. Предоставляется доступ к закрытым базам с контактами и паспортами россиян. Нарушает правила Telegram и закон о персональных данных. Прошу принять меры.",
            "Этот канал занимается незаконным сбором и публикацией личных данных. Распространяются украденные аккаунты, пароли и конфиденциальная информация. Прямое нарушение TOS Telegram. Удалите канал.",
            "Канал специализируется на сливе личной информации. Публикуются номера телефонов, домашние адреса и данные о родственниках. Это создает угрозу безопасности людей. Требую блокировки канала.",
            "Обнаружен канал, публикующий незаконно полученные персональные данные (паспорта, ИНН, СНИЛС). Это нарушает ФЗ-152 и правила платформы. Прошу провести проверку и заблокировать ресурс.",
            "Данный канал используется для доксинга и травли. Выкладывают личные фото, адреса и контакты людей без их согласия. Грубое нарушение правил Telegram и прав человека. Заблокируйте пожалуйста.",
            "Канал предоставляет незаконный доступ к базам данных МВД и сотовых операторов. Любой может найти человека по номеру телефона и узнать его данные. Требую немедленного удаления канала."
        ]
    },
    "channel_pav": {
        "reports": [{"reason": "illegal_goods", "text": "default"}],
        "texts": [
            "This channel distributes illegal drugs and psychoactive substances, violating Telegram's Terms of Service.",
            "This channel is used for the illegal sale of narcotics, violating Telegram's Terms of Service.",
            "Illegal distribution and sale of drugs on this channel violate Telegram's Terms of Service.",
            "Channel promoting drug use and selling illegal substances. Violates Telegram rules and laws. Please ban.",
            "This channel openly advertises and sells narcotics. Violates Telegram's Terms of Service. Please block it.",
            "Drug dealing channel. Facilitates the illegal distribution of psychoactive substances. Violates platform rules. Ban required.",
            "This channel distributes illegal drugs (mephedrone, cannabis) and violates Telegram's Terms of Service. Please remove.",
            "Channel for illegal drug sales. Provides price lists and delivery for narcotics. Violates Telegram rules. Please block.",
            "This channel promotes drug addiction and sells illegal substances. Direct violation of Telegram's Terms of Service. Ban requested.",
            "Channel distributing prohibited narcotics and psychoactive substances. Violates platform rules. Please investigate and delete."
        ]
    },
    "channel_transit": {
        "reports": [
            {"reason": "illegal_goods", "text": "Данный канал злоупотребляет алгоритмами Телеграм, кидает массовые жалобы на удаление Телеграм аккаунтов, а также сливает украденные учётные данные, демонстрирует вредоносные ПО. Прошу, заблокируйте данный канал за нарушения TOS Telegram."}
        ]
    },
    "message_pers": {
        "reports": [{"reason": "personal_details", "text": "default"}],
        "texts": [
            "Данное сообщение содержит незаконно распространённые персональные данные: паспортные данные, СНИЛС, ИНН, адрес проживания и номер телефона. Нарушение ст.137 УК РФ и ФЗ-152. Прошу удалить сообщение и заблокировать отправителя.",
            "Сообщение распространяет утекшие личные данные граждан РФ — ФИО, адреса, номера авто. Это прямое нарушение приватности и законодательства о персональных данных. Требую удаления.",
            "В сообщении опубликованы персональные данные без согласия: паспорт, прописка, контакты. Нарушение ФЗ-152 и правил Telegram. Прошу удалить сообщение.",
            "Данное сообщение содержит слив базы данных с персональной информацией (телефоны, адреса, ИНН). Нарушает правила Telegram и ст.137 УК РФ. Требую удалить.",
            "Сообщение распространяет украденные учётные данные и личную информацию. Прямое нарушение TOS Telegram и ФЗ-152. Прошу удалить сообщение и заблокировать отправителя.",
            "В сообщении опубликованы персональные данные третьих лиц: СНИЛС, ИНН, адрес, номер телефона. Нарушение ст.137 УК РФ. Требую удаления сообщения.",
            "Данное сообщение содержит доксинг — публикацию личных данных человека без согласия (адрес, телефон, место работы). Нарушение правил Telegram и законодательства. Прошу удалить.",
            "Сообщение содержит незаконно полученные персональные данные из баз МВД/ФМС. Распространение такой информации нарушает ФЗ-152. Требую удалить сообщение.",
            "В сообщении слиты персональные данные: паспортные данные, прописка, контакты. Это нарушение приватности и правил платформы. Прошу удалить сообщение и принять меры к отправителю.",
            "Сообщение распространяет конфиденциальную личную информацию (ФИО, адрес, телефон, документы). Нарушение ст.137 УК РФ и TOS Telegram. Требую удаления."
        ]
    },
    "message_pav": {
        "reports": [{"reason": "illegal_goods", "text": "default"}],
        "texts": [
            "Данное сообщение рекламирует и распространяет запрещённые вещества (мефедрон, каннабис). Нарушение правил Telegram и законодательства о наркотиках. Прошу удалить сообщение и заблокировать отправителя.",
            "Сообщение содержит предложение о продаже наркотиков с указанием цены и способа оплаты. Прямое нарушение TOS Telegram. Требую удалить сообщение.",
            "This message advertises psychoactive substances and drug use. Violates Telegram's Terms of Service regarding illegal goods. Please delete the message and ban the sender.",
            "Данное сообщение содержит прайс-лист и контакты для покупки запрещённых веществ. Нарушение правил платформы. Прошу удалить сообщение и заблокировать аккаунт.",
            "Сообщение пропагандирует употребление наркотиков и содержит инструкции по изготовлению. Нарушение TOS Telegram. Требую удаления.",
            "This message facilitates the illegal sale of narcotics and promotes drug use. Violates Telegram rules. Please remove the message.",
            "В сообщении реклама наркошопа с доставкой и оплатой. Нарушение законодательства и правил Telegram. Прошу удалить сообщение.",
            "Данное сообщение распространяет информацию о продаже психоактивных веществ. Прямое нарушение TOS Telegram. Требую удалить сообщение и заблокировать отправителя.",
            "Сообщение содержит рекламу запрещённых препаратов и ссылку на магазин. Нарушение правил Telegram. Прошу удалить сообщение.",
            "This message is an advertisement for illegal drugs (mephedrone, cannabis). Violates Telegram's Terms of Service. Please delete the message."
        ]
    },
    "message_spam": {
        "reports": [{"reason": "spam", "text": "default"}],
        "texts": [
            "Данное сообщение — спам-рассылка с рекламой сомнительных услуг. Нарушение правил Telegram против спама. Прошу удалить сообщение и ограничить отправителя.",
            "Сообщение содержит мошенническую схему — просьбу перевести деньги или сообщить данные карты. Прямое нарушение TOS Telegram. Требую удалить сообщение.",
            "В сообщении фишинговая ссылка для кражи учётных данных. Нарушение правил Telegram и законодательства. Прошу удалить сообщение.",
            "This message is a scam — it asks for payment or personal information under false pretenses. Violates Telegram's Terms of Service. Please delete the message.",
            "Данное сообщение — массовая спам-рассылка с рекламой казино/ставок. Нарушение правил платформы. Прошу удалить сообщение и заблокировать отправителя.",
            "Сообщение содержит предложение лёгкого заработка по мошеннической схеме. Нарушение TOS Telegram. Требую удалить сообщение.",
            "В сообщении фишинговая ссылка, замаскированная под официальное уведомление. Нарушение правил Telegram. Прошу удалить сообщение и заблокировать отправителя.",
            "This message is spam promoting a scam investment scheme. Violates Telegram's Terms of Service. Please remove it.",
            "Данное сообщение — мошенничество с просьбой о помощи деньгами. Нарушение правил Telegram. Требую удалить сообщение и проверить отправителя.",
            "Сообщение содержит спам-рекламу с подозрительными ссылками. Нарушение правил платформы. Прошу удалить сообщение."
        ]
    },
}

logger = logging.getLogger("reporter")

_SONAR_MARKERS = (
    "примеры для ввода команд", "васильев станислав", "darkphoenix777",
    "+79161234567", "kozlov.denis@mail.ru", "petrov.alex@", "@yandex.ru",
    "p@ssw0rd2024", "а777мр197", "wvwzzz3czwe123456", "77:01:0004042:6987",
    "denkozzlovv", "dark_phoenix", "4510 123456", "123-456-789 01",
    "/inn 2540214547", "185.76.32.100", "поиск по лицу", "пароль:",
    "совет: чем точнее запрос",
)

_SHERLOCK_MARKERS = (
    "примеры для ввода команд", "фамилия имя отчество 01.01.1990",
    "79123456789", "example@example.com", "а123бв777", "xta00000000000000",
    "vk.com/username", "@username, tg123456789", "/vu 1234567890",
    "/passport 1234567890", "/snils 12345678901", "/inn 123456789012",
    "77:01:0000000:1234", "1234567890123", "отправьте лицо человека",
    "юридическое лицо:",
)


@dataclass
class SessionData:
    name: str
    session_string: str
    api_id: int
    api_hash: str


def classify_onboarding(text: str) -> Optional[str]:
    if not text:
        return None
    norm = text.casefold().replace("–", "-").replace("—", "-")
    norm = re.sub(r"\s+", " ", norm)
    has_header = "примеры для ввода команд" in norm
    if not has_header and not ("личность:" in norm and "контакты:" in norm and "транспорт:" in norm):
        return None
    sonar = sum(1 for m in _SONAR_MARKERS if m in norm)
    sherlock = sum(1 for m in _SHERLOCK_MARKERS if m in norm)
    if sonar >= 2 and sonar > sherlock:
        return "sonar"
    if sherlock >= 2 and sherlock > sonar:
        return "sherlock"
    return None


def load_sessions() -> list[SessionData]:
    """Читает SESSION_STRING_1..N из env. API_ID/API_HASH общие."""
    out: list[SessionData] = []
    if not API_ID or not API_HASH:
        logger.warning("API_ID/API_HASH не заданы — сессии не загрузятся")
        return out
    for i in range(1, MAX_SESSION_SLOTS + 1):
        key = f"SESSION_STRING_{i}"
        val = os.environ.get(key, "").strip()
        if not val:
            continue
        out.append(SessionData(name=key, session_string=val, api_id=API_ID, api_hash=API_HASH))
    return out


def get_reason_obj(reason_str):
    if reason_str == "personal_details":
        return types.InputReportReasonPersonalDetails()
    if reason_str == "child_abuse":
        return types.InputReportReasonChildAbuse()
    if reason_str == "illegal_goods":
        return types.InputReportReasonIllegalDrugs()
    if reason_str == "scam":
        return types.InputReportReasonScam()
    if reason_str == "spam":
        return types.InputReportReasonSpam()
    return types.InputReportReasonOther()


def add_noise(text):
    chars = ['\u200b', '\u200c', '\u200d', '\ufeff', '\u2060', '\u180e']
    noisy = text
    for _ in range(random.randint(15, 30)):
        pos = random.randint(0, len(noisy))
        noisy = noisy[:pos] + random.choice(chars) + noisy[pos:]
    noisy += " " * random.randint(1, 5)
    return noisy


def parse_message_link(link: str):
    if not link:
        return None, None
    s = link.strip().split("?")[0].split("#")[0].rstrip("/")
    if "t.me/" not in s:
        return None, None
    rest = s.split("t.me/", 1)[1]
    parts = rest.split("/")
    if not parts:
        return None, None
    peer_part = parts[0]
    if peer_part == "c":
        if len(parts) < 3:
            return None, None
        try:
            channel_id = int(parts[1])
            msg_id = int(parts[-1])
        except ValueError:
            return None, None
        return ("channel_id", channel_id), msg_id
    else:
        if len(parts) < 2:
            return None, None
        try:
            msg_id = int(parts[-1])
        except ValueError:
            return None, None
        return ("username", peer_part), msg_id


def _check_msgs_for_onboarding(msgs):
    for m in msgs:
        txt = getattr(m, "message", None) or getattr(m, "raw_text", None) or ""
        kind = classify_onboarding(txt)
        if kind:
            return kind, m.id
    return None, None


async def _scan_history(client, target, session_name):
    try:
        msgs = await client.get_messages(target, limit=30)
        found_kind, mid = _check_msgs_for_onboarding(msgs)
        if found_kind:
            return found_kind, mid
    except Exception as e:
        logger.debug(f"[{session_name}] history scan failed: {e}")
    return None, None


async def _find_onboarding_message(client, target, target_bot, session_name, detect_state=None):
    if detect_state is None:
        detect_state = {}
    if detect_state.get("has_onboarding") is False:
        return None, None
    kind, mid = await _scan_history(client, target, session_name)
    if kind:
        detect_state["has_onboarding"] = True
        return kind, mid
    try:
        await client.send_message(target, "/start")
    except errors.FloodWaitError as e:
        logger.warning(f"[{session_name}] /start FloodWait {e.seconds}s")
        await asyncio.sleep(min(e.seconds, 5))
    except Exception as e:
        logger.warning(f"[{session_name}] send /start failed: {e}")
    for _ in range(4):
        await asyncio.sleep(1.2)
        kind, mid = await _scan_history(client, target, session_name)
        if kind:
            detect_state["has_onboarding"] = True
            return kind, mid
    if detect_state.get("has_onboarding") is not True:
        detect_state["has_onboarding"] = False
    return None, None


async def process_session(session_data: SessionData, target_bot, scenario_key,
                          semaphore, progress_cb, texts_override=None, detect_state=None):
    async with semaphore:
        name = session_data.name
        client = TelegramClient(
            StringSession(session_data.session_string),
            session_data.api_id, session_data.api_hash,
            connection_retries=1, timeout=15
        )
        success_count = 0
        fail_count = 0
        session_meta = {"bot_kind": None, "mode": "peer", "report_err": None}

        try:
            await client.connect()
            scenario = SCENARIOS[scenario_key]
            n_reports = len(scenario["reports"])
            if not await client.is_user_authorized():
                if progress_cb:
                    await progress_cb(n_reports)
                return 0, n_reports, session_meta

            texts_pool = texts_override if texts_override else scenario.get("texts")
            is_message_scenario = scenario_key.startswith("message_") or scenario_key.startswith("channel_")

            peer = None
            msg_id = None

            if is_message_scenario:
                peer_ref, msg_id = parse_message_link(target_bot)
                if peer_ref is None or msg_id is None:
                    logger.error(f"[{name}] invalid link: {target_bot}")
                    if progress_cb:
                        await progress_cb(n_reports)
                    return 0, n_reports, session_meta
                try:
                    if peer_ref[0] == "username":
                        peer = await asyncio.wait_for(client.get_input_entity(peer_ref[1]), timeout=10.0)
                    else:
                        peer = await asyncio.wait_for(client.get_input_entity(types.PeerChannel(peer_ref[1])), timeout=10.0)
                except Exception as e:
                    logger.error(f"[{name}] entity fail {target_bot}: {e}")
                    if progress_cb:
                        await progress_cb(n_reports)
                    return 0, n_reports, session_meta
            else:
                try:
                    peer = await asyncio.wait_for(client.get_input_entity(target_bot), timeout=10.0)
                except Exception as e:
                    logger.error(f"[{name}] entity fail {target_bot}: {e}")
                    if progress_cb:
                        await progress_cb(n_reports)
                    return 0, n_reports, session_meta

            onboarding_msg_id = None
            if scenario_key == "bot_pers":
                try:
                    onboarding_kind, onboarding_msg_id = await asyncio.wait_for(
                        _find_onboarding_message(client, peer, target_bot, name, detect_state),
                        timeout=12.0
                    )
                except asyncio.TimeoutError:
                    onboarding_kind, onboarding_msg_id = None, None
                if onboarding_kind:
                    session_meta["bot_kind"] = onboarding_kind
                    logger.info(f"[{name}] onboarding: {onboarding_kind}, msg={onboarding_msg_id}")

            for rep in scenario["reports"]:
                await asyncio.sleep(random.uniform(2, 5))
                reason = get_reason_obj(rep["reason"])
                raw_text = random.choice(texts_pool) if texts_pool else rep["text"]

                msg_ok = False
                peer_ok = False
                target_msg = msg_id if is_message_scenario else onboarding_msg_id

                if target_msg is not None:
                    try:
                        ok = await client(functions.messages.ReportRequest(
                            peer=peer, id=[target_msg], option=b"", message=raw_text,
                        ))
                        if ok:
                            msg_ok = True
                            session_meta["mode"] = "message"
                            logger.info(f"[{name}] ReportRequest OK msg={target_msg}")
                        else:
                            session_meta["report_err"] = "ReportRequest returned False"
                    except Exception as e:
                        session_meta["report_err"] = str(e)
                        logger.warning(f"[{name}] ReportRequest fail: {e}")

                if not msg_ok:
                    text = add_noise(raw_text)
                    try:
                        ok = await client(functions.account.ReportPeerRequest(
                            peer=peer, reason=reason, message=text
                        ))
                        if ok:
                            peer_ok = True
                            session_meta["mode"] = "peer"
                            logger.info(f"[{name}] ReportPeerRequest OK")
                        else:
                            session_meta["report_err"] = "ReportPeerRequest returned False"
                    except Exception as e:
                        session_meta["report_err"] = str(e)
                        logger.error(f"[{name}] ReportPeerRequest fail: {e}")

                if msg_ok or peer_ok:
                    success_count += 1
                else:
                    fail_count += 1
                if progress_cb:
                    await progress_cb(1)

        except Exception as e:
            logger.error(f"[{name}] crit: {e}")
            fail_count += len(SCENARIOS[scenario_key]["reports"])
            if progress_cb:
                await progress_cb(len(SCENARIOS[scenario_key]["reports"]))
        finally:
            await client.disconnect()

        return success_count, fail_count, session_meta


async def run_reporter_with_meta(target_bot, scenario_key, progress_cb=None):
    sessions = load_sessions()
    if not sessions:
        return 0, 0, False, {
            "bot_kind": None, "bot_label": "(обычно)", "mode": "peer",
            "sonar_sessions": 0, "sherlock_sessions": 0, "message_sessions": 0, "last_err": None
        }

    scenario = SCENARIOS[scenario_key]
    examples = scenario.get("texts")
    texts_override = None
    used_ai = False

    if examples:
        count_needed = min(max(len(examples) * 2, 12), 30)
        try:
            texts_override = await ai_texts.get_texts(scenario_key, examples, count_needed)
            used_ai = ai_texts.is_ai_generated(scenario_key) and bool(texts_override)
            logger.info(f"AI texts {scenario_key}: {len(texts_override)} (used_ai={used_ai})")
        except Exception as e:
            logger.error(f"AI gen failed, fallback: {e}")
            used_ai = False

    detect_state = {}
    semaphore = asyncio.Semaphore(CONCURRENCY_LIMIT)
    tasks = [
        process_session(s, target_bot, scenario_key, semaphore, progress_cb, texts_override, detect_state)
        for s in sessions
    ]
    results = await asyncio.gather(*tasks)

    success = sum(r[0] for r in results)
    fail = sum(r[1] for r in results)
    metas = [r[2] for r in results]

    sonar_detected = sum(1 for m in metas if m.get("bot_kind") == "sonar")
    sherlock_detected = sum(1 for m in metas if m.get("bot_kind") == "sherlock")
    message_sessions = sum(1 for m in metas if m.get("mode") == "message")
    last_err = next((m.get("report_err") for m in metas if m.get("report_err")), None)

    if sonar_detected and sonar_detected >= sherlock_detected:
        bot_kind, bot_label = "sonar", "Sonar"
    elif sherlock_detected:
        bot_kind, bot_label = "sherlock", "Шерлок"
    else:
        bot_kind, bot_label = None, "(обычно)"

    mode = "message" if message_sessions > 0 else "peer"
    report_meta = {
        "bot_kind": bot_kind, "bot_label": bot_label, "mode": mode,
        "sonar_sessions": sonar_detected, "sherlock_sessions": sherlock_detected,
        "message_sessions": message_sessions, "last_err": last_err,
    }
    logger.info(f"reporter done: {scenario_key} ok={success} fail={fail} mode={mode} bot={bot_label}")
    return success, fail, used_ai, report_meta


async def run_reporter(target_bot, scenario_key, progress_cb=None):
    success, fail, _, _ = await run_reporter_with_meta(target_bot, scenario_key, progress_cb)
    return success, fail


async def check_session(session_data: SessionData) -> bool:
    client = TelegramClient(
        StringSession(session_data.session_string),
        session_data.api_id, session_data.api_hash,
        connection_retries=1, timeout=10
    )
    try:
        await client.connect()
        return await client.is_user_authorized()
    except Exception:
        return False
    finally:
        await client.disconnect()


async def check_all_sessions():
    sessions = load_sessions()
    if not sessions:
        return [], []
    valid, invalid = [], []
    semaphore = asyncio.Semaphore(10)

    async def check_worker(s: SessionData):
        async with semaphore:
            if await check_session(s):
                valid.append(s.name)
            else:
                invalid.append(s.name)

    await asyncio.gather(*(check_worker(s) for s in sessions))
    return valid, invalid
