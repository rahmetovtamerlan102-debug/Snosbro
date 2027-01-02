# ai_texts.py
# Python 3.9+
# AI-генератор текстов жалоб через OpenRouter (или любой OpenAI-совместимый endpoint).
# Если AI_API_URL/AI_API_KEY не заданы — возвращает исходные примеры (фолбэк).
#
# ENV:
#   AI_API_URL   — https://openrouter.ai/api/v1/chat/completions
#   AI_API_KEY   — sk-or-v1-...
#   AI_MODEL     — deepseek/deepseek-r1:free  (или meta-llama/llama-3.3-70b-instruct:free)
#   AI_TIMEOUT   — 45 (сек)
#   AI_RETRIES   — 2
#   AI_CACHE     — ai_cache.json (путь к файлу кэша)

import os
import re
import json
import logging
import pathlib
from typing import Optional

import aiohttp

logger = logging.getLogger("ai_texts")

AI_API_URL = os.environ.get("AI_API_URL", "")
AI_API_KEY = os.environ.get("AI_API_KEY", "")
AI_MODEL = os.environ.get("AI_MODEL", "deepseek/deepseek-r1:free")
AI_TIMEOUT = float(os.environ.get("AI_TIMEOUT", "45"))
AI_RETRIES = int(os.environ.get("AI_RETRIES", "2"))
AI_CACHE_PATH = pathlib.Path(os.environ.get("AI_CACHE", "ai_cache.json"))

_CACHE: dict[str, list[str]] = {}
_LOADED = False


def _load_cache() -> None:
    """Читает кэш с диска один раз при первом обращении."""
    global _LOADED
    if _LOADED:
        return
    _LOADED = True
    try:
        if AI_CACHE_PATH.exists():
            raw = AI_CACHE_PATH.read_text(encoding="utf-8")
            data = json.loads(raw)
            if isinstance(data, dict):
                for k, v in data.items():
                    if isinstance(v, list) and all(isinstance(x, str) for x in v):
                        _CACHE[k] = v
                logger.info(f"AI cache loaded: {len(_CACHE)} scenarios from {AI_CACHE_PATH}")
    except Exception as e:
        logger.warning(f"AI cache load failed: {e}")


def _save_cache() -> None:
    """Пишет кэш на диск (atomic-ish через временный файл)."""
    try:
        tmp = AI_CACHE_PATH.with_suffix(AI_CACHE_PATH.suffix + ".tmp")
        tmp.write_text(json.dumps(_CACHE, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(AI_CACHE_PATH)
        logger.info(f"AI cache saved: {len(_CACHE)} scenarios -> {AI_CACHE_PATH}")
    except Exception as e:
        logger.warning(f"AI cache save failed: {e}")


def is_ai_generated(scenario_key: str) -> bool:
    _load_cache()
    return scenario_key in _CACHE and bool(_CACHE[scenario_key])


def _strip_fences(s: str) -> str:
    """Убирает ```json ... ``` / ``` ... ``` и leading/trailing мусор."""
    s = s.strip()
    if s.startswith("```"):
        # снять первую строку с ```
        s = re.sub(r"^```[a-zA-Z0-9_]*\s*", "", s)
        s = re.sub(r"\s*```\s*$", "", s)
    return s.strip()


def _extract_json_array(s: str) -> Optional[list[str]]:
    """Достаёт первый JSON-массив строк из текста. Терпит мусор до/после."""
    if not s:
        return None
    s = _strip_fences(s)
    # try whole
    try:
        arr = json.loads(s)
        if isinstance(arr, list) and all(isinstance(x, str) for x in arr):
            return [x.strip() for x in arr if x.strip()]
    except Exception:
        pass
    # try extract [...] скобочный блок
    m = re.search(r"\[[\s\S]*\]", s)
    if m:
        try:
            arr = json.loads(m.group(0))
            if isinstance(arr, list) and all(isinstance(x, str) for x in arr):
                return [x.strip() for x in arr if x.strip()]
        except Exception:
            pass
    return None


def _build_prompt(examples: list[str], count: int) -> str:
    ex = "\n".join(f"- {t}" for t in examples[:8])
    return (
        "Ты — генератор текстов жалоб в поддержку Telegram.\n"
        f"На основе примеров ниже создай ровно {count} новых уникальных текстов жалоб.\n"
        "Требования:\n"
        "- Сохрани язык, тон и смысл примеров.\n"
        "- Не копируй дословно — перефразируй.\n"
        "- Каждый текст — самостоятельная жалоба 1–2 предложения.\n"
        "- Верни ТОЛЬКО JSON-массив строк, без пояснений и без markdown.\n\n"
        f"Примеры:\n{ex}\n\n"
        f"Верни JSON-массив из {count} строк."
    )


async def _call_ai(prompt: str) -> Optional[str]:
    """Один запрос к OpenAI-совместимому API. Возвращает content или None."""
    payload = {
        "model": AI_MODEL,
        "messages": [
            {"role": "system", "content": "Ты возвращаешь только валидный JSON-массив строк. Без markdown."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.9,
        "max_tokens": 2000,
    }
    headers = {
        "Authorization": f"Bearer {AI_API_KEY}",
        "Content-Type": "application/json",
        # OpenRouter рекомендует эти два заголовка (опционально, но полезно для статистики)
        "HTTP-Referer": os.environ.get("AI_REFERER", "https://localhost"),
        "X-Title": os.environ.get("AI_TITLE", "bobsnos"),
    }
    timeout = aiohttp.ClientTimeout(total=AI_TIMEOUT)
    async with aiohttp.ClientSession(timeout=timeout) as s:
        async with s.post(AI_API_URL, json=payload, headers=headers) as r:
            body_text = await r.text()
            if r.status != 200:
                logger.warning(f"AI API {r.status}: {body_text[:300]}")
                return None
            data = json.loads(body_text)

    # OpenRouter / OpenAI chat completion
    try:
        choice = data["choices"][0]
        msg = choice.get("message") or {}
        content = msg.get("content")

        # DeepSeek R1 может вернуть content=None, а текст уйти в reasoning_content
        if not content:
            rc = msg.get("reasoning_content") or choice.get("reasoning")
            if rc:
                logger.info("AI content empty, using reasoning_content fallback")
                content = rc

        # content может быть списком (некоторые провайдеры)
        if isinstance(content, list):
            parts = []
            for p in content:
                if isinstance(p, dict) and p.get("type") == "text":
                    parts.append(p.get("text", ""))
                elif isinstance(p, str):
                    parts.append(p)
            content = "".join(parts)

        return content if isinstance(content, str) else None
    except Exception as e:
        logger.warning(f"AI response parse error: {e}; body={body_text[:200]}")
        return None


async def get_texts(scenario_key: str, examples: list[str], count: int) -> list[str]:
    """Возвращает count уникальных текстов. Кэш на диске. Фолбэк на examples."""
    _load_cache()

    if scenario_key in _CACHE and _CACHE[scenario_key]:
        return list(_CACHE[scenario_key])

    if not AI_API_URL or not AI_API_KEY:
        return list(examples)

    prompt = _build_prompt(examples, count)
    last_err = None

    for attempt in range(1, AI_RETRIES + 1):
        try:
            content = await _call_ai(prompt)
            if not content:
                last_err = "empty content"
                logger.warning(f"AI attempt {attempt}/{AI_RETRIES} empty content")
                continue

            arr = _extract_json_array(content)
            if not arr:
                last_err = "no json array in response"
                logger.warning(f"AI attempt {attempt}/{AI_RETRIES} no json; head={content[:200]!r}")
                continue

            # нормализация: уникальность, обрезка длины
            seen = set()
            cleaned: list[str] = []
            for t in arr:
                t = t.strip().strip('"').strip()
                if len(t) < 10 or len(t) > 500:
                    continue
                key = t.casefold()
                if key in seen:
                    continue
                seen.add(key)
                cleaned.append(t)

            if len(cleaned) < max(3, count // 3):
                last_err = f"too few valid ({len(cleaned)})"
                logger.warning(f"AI attempt {attempt}/{AI_RETRIES} too few valid: {len(cleaned)}")
                continue

            _CACHE[scenario_key] = cleaned
            _save_cache()
            logger.info(f"AI texts {scenario_key}: {len(cleaned)} (attempt {attempt})")
            return cleaned

        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
            logger.error(f"AI attempt {attempt}/{AI_RETRIES} failed: {last_err}")

    logger.warning(f"AI gen failed for {scenario_key} ({last_err}); fallback to examples")
    return list(examples)
