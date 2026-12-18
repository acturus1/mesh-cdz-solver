#!/usr/bin/env python3
"""
ЦДЗ МЭШ — интерактивный помощник.

Что умеет:
  * показывает список цифровых домашних заданий (ЦДЗ) из дневника МЭШ;
  * запускает выбранное ЦДЗ и получает все задания;
  * показывает задания, варианты ответа и картинки;
  * даёт ввести ответ вручную и сразу отправляет его в ЦДЗ;
  * автоматически проходит ЦДЗ по своим завершённым попыткам и банку ответов;
  * ограничивает выполнение диапазоном/списком заданий (--tasks);
  * в конце показывает первый вопрос и ответы по всем заданиям;
  * печатает готовый промт для внешней нейросети по неизвестным заданиям;
  * по желанию завершает попытку.

Примеры:
  python cdz.py list
  python cdz.py list --date 2026-12-10
  python cdz.py solve
  python cdz.py solve --index 3
  python cdz.py solve --homework-id 360050255 --material-id 5e6dfa8a-93c6-5fec-bc80-b2919109cb59
  python cdz.py show attempts/attempt_....json
  python cdz.py solve --attempt-file attempts/attempt_....json
  python cdz.py auto --date 2026-11-19 --index 1 --tasks 2-4,7 --text-answers
  python cdz.py auto --date 2026-11-19 --index 1 --duration 15 --duration-jitter 3

Данные для авторизации берутся из .env:
  MESH_TOKEN          — токен МЭШ (получается по ссылке из README)
  PROFILE_ID          — id профиля ученика (необязательно, берётся из токена)
  PERSON_ID           — guid ученика (необязательно, берётся из токена)
"""

from __future__ import annotations

import argparse
import base64
import json
import logging
import os
import random
import re
import sys
import threading
import time
import uuid
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from itertools import combinations
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Iterable

import requests
from dotenv import load_dotenv


def _resolve_root() -> Path:
    """Каталог для .env, ответов и попыток.

    В собранном PyInstaller-приложении файлы должны лежать рядом с
    исполняемым файлом, а не во временной папке распаковки.
    Android-приложение задаёт свой приватный каталог через CDZ_DATA_ROOT.
    """
    override = os.getenv("CDZ_DATA_ROOT")
    if override:
        return Path(override).expanduser().resolve()
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


ROOT = _resolve_root()
ENV_PATH = ROOT / ".env"
load_dotenv(ENV_PATH)

__version__ = "2.5.1"
_CONFIG_LOCK = threading.RLock()
_DATA_LOCK = threading.RLock()

DIARY_BASE = "https://school.mos.ru"
UCHEBNIK_BASE = "https://uchebnik.mos.ru"
MESH_TOKEN_REFRESH_URL = f"{DIARY_BASE}/v2/token/refresh"
MESH_REFRESH_SUBSYSTEMS = ("2", "familyweb")
MESH_REFRESH_LINK = (
    "https://school.mos.ru/?backUrl="
    "https%3A%2F%2Fschool.mos.ru%2Fv2%2Ftoken%2Frefresh"
    "%3FroleId%3D1%26subsystem%3D2"
)
PROFILE_URL = f"{DIARY_BASE}/api/family/mobile/v1/profile"
EOM_REFRESH_URL = f"{UCHEBNIK_BASE}/acl/api/session/v2/refresh"
LOG_DIR = ROOT / "logs"
DEFAULT_LOG_FILE = LOG_DIR / "cdz.log"
TOKEN_REFRESH_MARGIN_SECONDS = 300
EOM_REFRESH_MARGIN_SECONDS = 120
EVENTS_URL = f"{DIARY_BASE}/api/eventcalendar/v1/api/events"
LESSON_URL = f"{DIARY_BASE}/api/family/mobile/v1/lesson_schedule_items/{{event_id}}"
LAUNCH_URL = f"{DIARY_BASE}/api/ej/partners/v1/homeworks/launch"
OAUTH_URL = (
    f"{DIARY_BASE}/v1/oauth/authorize"
    "?client_id=library"
    "&redirect_uri=https%3A%2F%2Fuchebnik.mos.ru%2Flauncher%2Fauthenticate"
    "&response_mode=query"
    "&response_type=code"
    "&scope=email+phone+profile+oic_given_name+oic_family_name+oic_middle_name+oic_birthdate"
    "&state={state}"
)
CALLBACK_URL = f"{UCHEBNIK_BASE}/acl/api/session/v2/callback"
REST_SECURE = f"{UCHEBNIK_BASE}/webtests/exam/rest/secure"
ANSWER_URL = f"{REST_SECURE}/challenge/task/answer"
ASSIGNMENTS_MY_URL = f"{REST_SECURE}/challenge/{{challenge_id}}/assignments/my"
CONTEXT_RESULT_URL = (
    f"{REST_SECURE}/challenge/assignment/context/{{context_id}}/result"
)
ATTEMPT_RESULT_URL = (
    f"{REST_SECURE}/challenge/{{challenge_id}}/attempt/{{attempt_id}}/result"
)
PREVIEW_URL = (
    f"{REST_SECURE}/challenge/specification/{{spec_id}}/preview"
)
PREVIEW_MODE = "preview_olympiad"
PREVIEW_MODES = ("default", "preview_olympiad")
PREVIEW_ORACLE_MAX_ROUNDS = 8
PREVIEW_ORACLE_MAX_REQUESTS = 160
PREVIEW_ORACLE_MAX_MULTIPLE_OPTIONS = 4
TASK_ANSWERS_URL = f"{REST_SECURE}/challenge/task/answers"
ANSWER_BANK_PATH = ROOT / "answers" / "task_answers.json"
WRONG_ANSWERS_PATH = ROOT / "answers" / "wrong_answers.json"
LIBRARY_SEARCH_URL = f"{UCHEBNIK_BASE}/search/api/v2/materials"

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64; rv:160.0) "
    "Gecko/20100101 Firefox/160.0"
)

TYPE_LABELS = {
    "answer/single": "один вариант",
    "answer/multiple": "несколько вариантов",
    "answer/string": "текстовый ответ",
    "answer/string/multiple": "несколько текстовых ответов",
    "answer/number": "число",
    "answer/number/interval": "число/интервал",
    "answer/order": "упорядочивание",
    "answer/match": "сопоставление",
    "answer/groups": "распределение по группам",
}

TYPE_INSTRUCTIONS = {
    "answer/single": (
        "Введи номер варианта (1, 2, 3...), id варианта или точный текст варианта."
    ),
    "answer/multiple": (
        "Введи номера вариантов через запятую или пробел, например: 1, 3, 4."
    ),
    "answer/string": (
        "Введи текст ответа. Если полей несколько — раздели значения через  |||  "
        "(три вертикальные черты)."
    ),
    "answer/string/multiple": (
        "Введи ответы по порядку, разделяя их через  |||  "
        "(три вертикальные черты)."
    ),
    "answer/number": (
        "Введи число. Десятичную часть можно писать через точку или запятую. "
        "Если чисел несколько — раздели их точкой с запятой."
    ),
    "answer/number/interval": (
        "Введи число или интервал, например: 42 или 10-20."
    ),
    "answer/order": (
        "Введи номера вариантов в нужном порядке, например: 3 1 2."
    ),
    "answer/match": (
        "Введи пары «номер источника - номер цели», например: 1-3, 2-1."
    ),
    "answer/groups": (
        "Введи пары «номер элемента - номер группы», например: 1-2, 2-1, 3-1."
    ),
}

HELP_TEXT = """
Команды:
  Enter  — пропустить задание
  q      — выйти из прохождения (уже отправленные ответы останутся в ЦДЗ)
  ?      — показать эту подсказку
  {json} — отправить произвольный JSON-ответ, например:
           {{"@answer_type": "answer/string", "string": ["Москва"]}}
""".strip()


logger = logging.getLogger("cdz")


class CdzError(Exception):
    pass


def configure_console() -> None:
    """Включить UTF-8 и не падать на символах в старом cmd.exe."""
    if sys.platform == "win32":
        os.environ.setdefault("PYTHONUTF8", "1")
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def setup_logging(
    level: str = "INFO",
    log_file: str | Path | None = None,
    *,
    console: bool = True,
) -> None:
    """Настроить файл логов и краткий вывод предупреждений в консоль."""
    log_path = Path(log_file).expanduser() if log_file else DEFAULT_LOG_FILE
    if not log_path.is_absolute():
        log_path = ROOT / log_path
    log_path.parent.mkdir(parents=True, exist_ok=True)
    numeric_level = getattr(logging, str(level).upper(), logging.INFO)

    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    for handler in list(root.handlers):
        root.removeHandler(handler)

    file_handler = RotatingFileHandler(
        log_path,
        maxBytes=2 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setLevel(numeric_level)
    file_handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)-8s %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    root.addHandler(file_handler)

    if console and sys.stderr is not None:
        console_handler = logging.StreamHandler(sys.stderr)
        console_handler.setLevel(
            logging.DEBUG
            if numeric_level <= logging.DEBUG
            else logging.WARNING
        )
        console_handler.setFormatter(
            logging.Formatter("%(levelname)s: %(message)s")
        )
        root.addHandler(console_handler)
    logger.debug("Логирование включено: %s (%s)", log_path, level.upper())


@dataclass
class CdzItem:
    index: int
    event_date: str
    subject: str
    title: str
    homework_entry_id: int
    material_uuid: str
    description: str = ""
    event_id: int | None = None


@dataclass
class UchebnikSession:
    token: str
    profile_id: str
    user_id: str


# ---------------------------------------------------------------------------
# .env и токены
# ---------------------------------------------------------------------------


def get_env(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name, default)
    if isinstance(value, str):
        value = value.strip()
        if value.lower().startswith("bearer "):
            value = value[7:].strip()
    return value or None


_AUTH_TOKEN_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyz"
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "0123456789"
    "._~+/=%:-"
)


def validate_auth_token(value: str, name: str) -> str:
    """Проверить, что токен безопасно передавать в HTTP-заголовке/cookie."""
    text = str(value or "").strip()
    if not text:
        raise CdzError(f"{name} не задан.")
    for index, char in enumerate(text):
        if char in _AUTH_TOKEN_CHARS:
            continue
        position = index + 1
        if char.isspace():
            detail = (
                "содержит пробел или перенос строки "
                f"в позиции {position}"
            )
        elif ord(char) > 127:
            detail = (
                f"содержит недопустимый символ «{char}» "
                f"(U+{ord(char):04X}) в позиции {position}"
            )
        else:
            detail = (
                f"содержит недопустимый символ {char!r} "
                f"в позиции {position}"
            )
        if "…" in text:
            hint = (
                "\nПохоже, токен скопирован не полностью: в браузере "
                "длинное значение может обрезаться многоточием. "
                "Скопируй токен целиком."
            )
        else:
            hint = (
                f"\nЗамени {name} в .env на полный токен."
            )
        raise CdzError(
            f"{name} {detail}.{hint}\n"
            f"Ссылка для получения токена: {MESH_REFRESH_LINK}"
        )
    return text


def jwt_payload(token: str) -> dict[str, Any]:
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        data = json.loads(base64.urlsafe_b64decode(part))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


@dataclass
class Config:
    token: str
    profile_id: str
    person_id: str


def token_seconds_left(token: str) -> int | None:
    payload = jwt_payload(token)
    exp = payload.get("exp")
    if not exp:
        return None
    try:
        return int(exp) - int(time.time())
    except (TypeError, ValueError):
        return None


def token_expiry_text(token: str) -> str:
    payload = jwt_payload(token)
    exp = payload.get("exp")
    if not exp:
        return "срок действия неизвестен"
    try:
        dt = datetime.fromtimestamp(int(exp)).astimezone()
        return dt.strftime("%Y-%m-%d %H:%M:%S %z")
    except (TypeError, ValueError, OSError):
        return "срок действия неизвестен"


def extract_profile_id(payload: dict[str, Any]) -> str:
    profiles = payload.get("prf")
    if isinstance(profiles, list):
        for profile in profiles:
            if (
                isinstance(profile, dict)
                and str(profile.get("type") or "") == "student"
                and profile.get("id")
            ):
                return str(profile["id"])
        for profile in profiles:
            if isinstance(profile, dict) and profile.get("id"):
                return str(profile["id"])
    for key in ("profile_id", "profileId", "prid"):
        value = payload.get(key)
        if value:
            return str(value)
    return ""


def extract_person_id(payload: dict[str, Any]) -> str:
    for key in ("msh", "person_id", "personId", "prs"):
        value = payload.get(key)
        if value:
            return str(value)
    return ""


def _atomic_write_text(path: Path, text: str) -> None:
    """Записать файл целиком, не оставляя частично записанный JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(
        f"{path.name}.tmp-{os.getpid()}-{threading.get_ident()}"
    )
    try:
        tmp_path.write_text(text, encoding="utf-8")
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def update_env_file(updates: dict[str, str]) -> None:
    """Аккуратно обновить значения в .env, сохранив остальные строки."""
    with _CONFIG_LOCK:
        lines: list[str] = []
        if ENV_PATH.exists():
            lines = ENV_PATH.read_text(encoding="utf-8").splitlines()

        remaining = dict(updates)
        result: list[str] = []
        for line in lines:
            match = re.match(r"^(\s*)([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
            if match and match.group(2) in remaining:
                key = match.group(2)
                result.append(f"{match.group(1)}{key}={remaining.pop(key)}")
            else:
                result.append(line)
        for key, value in remaining.items():
            result.append(f"{key}={value}")

        content = "\n".join(result).rstrip("\n") + "\n"
        tmp_path = ENV_PATH.with_name(
            f"{ENV_PATH.name}.tmp-{os.getpid()}-{threading.get_ident()}"
        )
        try:
            tmp_path.write_text(content, encoding="utf-8")
            if ENV_PATH.exists():
                try:
                    os.chmod(tmp_path, ENV_PATH.stat().st_mode)
                except OSError:
                    pass
            os.replace(tmp_path, ENV_PATH)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
        logger.info("Файл .env обновлён: %s", ", ".join(updates))


def _looks_like_jwt(value: str) -> bool:
    text = value.strip()
    if not 40 <= len(text) <= 16384:
        return False
    if any(
        ord(char) <= 0x20 or ord(char) == 0x7F or char == ";"
        for char in text
    ):
        return False
    parts = text.split(".")
    if len(parts) != 3 or not all(parts):
        return False
    if not all(
        re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", part) for part in parts
    ):
        return False
    return bool(jwt_payload(text))


_REFRESH_TOKEN_KEYS = frozenset(
    {
        "token",
        "aupd_token",
        "accesstoken",
        "access_token",
        "auth_token",
        "authtoken",
        "jwt",
    }
)
_EMBEDDED_JWT_RE = re.compile(
    r"[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{1,}={0,2}"
)
_COOKIE_TOKEN_RE = re.compile(
    r"(?:^|[;,]\s*)(?:aupd_token|access_token|auth_token)="
    r'(?:"([^"]+)"|([^;,\s]+))',
    re.IGNORECASE,
)


def _extract_token_from_json_node(node: Any, depth: int = 0) -> str:
    if depth > 6:
        return ""
    if isinstance(node, str):
        candidate = node.strip()
        return candidate if _looks_like_jwt(candidate) else ""
    if isinstance(node, list):
        for item in node:
            token = _extract_token_from_json_node(item, depth + 1)
            if token:
                return token
        return ""
    if isinstance(node, dict):
        for key, value in node.items():
            if (
                isinstance(key, str)
                and key.strip().lower() in _REFRESH_TOKEN_KEYS
                and isinstance(value, str)
                and _looks_like_jwt(value.strip())
            ):
                return value.strip()
        for value in node.values():
            token = _extract_token_from_json_node(value, depth + 1)
            if token:
                return token
    return ""


def extract_refreshed_token(raw: str) -> str:
    """Достать новый JWT из ответа /v2/token/refresh (JSON, текст, HTML)."""
    text = str(raw or "").strip().lstrip("\ufeff")
    if not text or len(text) > 65536:
        return ""
    if text.startswith(("{", "[")):
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if data is not None:
            return _extract_token_from_json_node(data)
    if text.startswith('"') and text.endswith('"'):
        try:
            unquoted = json.loads(text)
        except ValueError:
            unquoted = text.strip('"').strip()
        if isinstance(unquoted, str):
            text = unquoted.strip()
    if _looks_like_jwt(text):
        return text
    for match in _EMBEDDED_JWT_RE.finditer(text):
        candidate = match.group(0)
        if _looks_like_jwt(candidate):
            return candidate
    return ""


def _extract_token_from_url(url: str) -> str:
    text = str(url or "").strip()
    if not text:
        return ""
    token = extract_refreshed_token(text)
    if token:
        return token
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return ""
    for source in (parsed.query, parsed.fragment):
        if not source:
            continue
        if "=" in source:
            values = urllib.parse.parse_qs(source, keep_blank_values=False)
            candidates = [
                value
                for key in (
                    "token",
                    "aupd_token",
                    "access_token",
                    "accessToken",
                    "auth_token",
                )
                for value in (values.get(key) or [])
            ]
        else:
            candidates = [source]
        for candidate in candidates:
            token = extract_refreshed_token(
                urllib.parse.unquote(candidate)
            )
            if token:
                return token
    return ""


def _extract_token_from_cookie_headers(values: Iterable[str]) -> str:
    for header in values:
        for match in _COOKIE_TOKEN_RE.finditer(str(header or "")):
            raw_value = (match.group(1) or match.group(2) or "").strip('"')
            token = extract_refreshed_token(
                urllib.parse.unquote(raw_value)
            )
            if token:
                return token
    return ""


def _response_header_values(resp: Any, name: str) -> list[str]:
    values: list[str] = []
    headers = getattr(resp, "headers", None)
    if headers is not None:
        try:
            items = headers.items()
        except Exception:
            items = ()
        try:
            for key, value in items:
                if str(key).lower() != name.lower():
                    continue
                if isinstance(value, str):
                    values.append(value)
                elif isinstance(value, (list, tuple)):
                    values.extend(
                        str(item) for item in value if isinstance(item, str)
                    )
        except Exception:
            pass
    raw_headers = getattr(getattr(resp, "raw", None), "headers", None)
    getlist = getattr(raw_headers, "getlist", None)
    if callable(getlist):
        try:
            extra = getlist(name)
        except Exception:
            extra = ()
        if isinstance(extra, (list, tuple)):
            for item in extra:
                if isinstance(item, str) and item not in values:
                    values.append(item)
    return values


def _extract_token_from_response(resp: Any, raw_text: str) -> str:
    token = extract_refreshed_token(raw_text)
    if token:
        return token
    for location in _response_header_values(resp, "Location"):
        token = _extract_token_from_url(location)
        if token:
            return token
    token = _extract_token_from_cookie_headers(
        _response_header_values(resp, "Set-Cookie")
    )
    if token:
        return token
    cookies = getattr(resp, "cookies", None)
    if cookies is not None:
        for name in ("aupd_token", "access_token", "auth_token"):
            try:
                value = cookies.get(name)
            except Exception:
                continue
            if isinstance(value, str):
                token = extract_refreshed_token(
                    urllib.parse.unquote(value)
                )
                if token:
                    return token
    return ""


def refresh_mesh_token(
    token: str,
    *,
    profile_id: str | None = None,
    role_id: str = "1",
    subsystems: tuple[str, ...] = MESH_REFRESH_SUBSYSTEMS,
    timeout: int = 30,
) -> str:
    """Продлить токен МЭШ через GET /v2/token/refresh с Bearer-токеном."""
    token = validate_auth_token(token, "MESH_TOKEN")
    role_id = str(role_id or "1").strip()
    if not re.fullmatch(r"[0-9]{1,12}", role_id):
        role_id = "1"
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/plain, */*",
        "Authorization": f"Bearer {token}",
        "Auth-Token": token,
        "X-Mes-Subsystem": "familyweb",
        "X-Mes-RoleId": role_id,
        "Profile-Type": "student",
    }
    if profile_id and str(profile_id).strip():
        headers["Profile-Id"] = str(profile_id).strip()

    session = requests.Session()
    last_status: int | None = None
    last_error: Exception | None = None
    got_invalid_body = False
    tried: list[str] = []
    for subsystem in subsystems or ("2",):
        subsystem = str(subsystem or "").strip()
        if not subsystem or subsystem in tried:
            continue
        tried.append(subsystem)
        try:
            resp = session.get(
                MESH_TOKEN_REFRESH_URL,
                params={"roleId": role_id, "subsystem": subsystem},
                headers=headers,
                timeout=timeout,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            last_error = exc
            logger.debug(
                "Обновление MESH_TOKEN: ошибка сети (subsystem=%s): %s",
                subsystem,
                exc,
            )
            continue
        status = int(getattr(resp, "status_code", 0) or 0)
        if not 200 <= status < 400:
            last_status = status
            logger.debug(
                "Обновление MESH_TOKEN: HTTP %s (subsystem=%s)",
                status,
                subsystem,
            )
            continue
        raw_text = resp.text if isinstance(
            getattr(resp, "text", None), str
        ) else ""
        new_token = _extract_token_from_response(resp, raw_text)
        if not new_token:
            if status >= 300:
                last_status = status
            else:
                got_invalid_body = True
            logger.debug(
                "Обновление MESH_TOKEN: в ответе нет токена "
                "(HTTP %s, subsystem=%s)",
                status,
                subsystem,
            )
            continue
        try:
            new_token = validate_auth_token(new_token, "MESH_TOKEN")
        except CdzError:
            got_invalid_body = True
            continue
        if not jwt_payload(new_token):
            got_invalid_body = True
            continue
        logger.info(
            "Токен MESH_TOKEN обновлён через /v2/token/refresh, "
            "действует до %s",
            token_expiry_text(new_token),
        )
        return new_token

    if last_status is not None:
        logger.warning(
            "Обновление MESH_TOKEN не удалось: HTTP %s", last_status
        )
        detail = f"HTTP {last_status}"
        if last_error is not None:
            detail += f"; сетевая ошибка: {last_error}"
        raise CdzError(
            "Не удалось автоматически обновить MESH_TOKEN "
            f"({detail}). Открой ссылку, войди в МЭШ и скопируй "
            f"новый токен:\n{MESH_REFRESH_LINK}"
        )
    if last_error is not None:
        logger.warning(
            "Обновление MESH_TOKEN не удалось: %s", last_error
        )
        raise CdzError(
            f"Не удалось обновить токен: {last_error}. Открой ссылку, "
            f"войди в МЭШ и скопируй новый токен:\n{MESH_REFRESH_LINK}"
        ) from last_error
    if got_invalid_body:
        raise CdzError(
            "Сервер обновления токена вернул некорректный ответ. "
            "Открой ссылку, войди в МЭШ и скопируй новый токен:\n"
            f"{MESH_REFRESH_LINK}"
        )
    raise CdzError(
        "Не удалось обновить токен: не заданы подсистемы запроса."
    )


def fetch_profile_id_from_token(token: str) -> str:
    """Получить profile_id по одному токену через mobile API дневника."""
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Authorization": f"Bearer {token}",
            "Auth-Token": token,
            "X-Mes-Subsystem": "familymp",
            "Client-Type": "diary-mobile",
        }
    )
    try:
        resp = session.get(PROFILE_URL, timeout=30)
    except requests.RequestException as exc:
        raise CdzError(
            f"Не удалось получить profile_id из токена: {exc}"
        ) from exc
    if not resp.ok:
        raise CdzError(
            "Не удалось получить profile_id из токена: "
            f"HTTP {resp.status_code}. Проверь MESH_TOKEN или укажи "
            "PROFILE_ID в .env."
        )
    try:
        data = resp.json()
    except ValueError as exc:
        raise CdzError("Профиль вернул не JSON.") from exc

    profile = data.get("profile") if isinstance(data, dict) else None
    if isinstance(profile, dict):
        if str(profile.get("type") or "") == "student" and profile.get("id"):
            return str(profile["id"])
    children = data.get("children") if isinstance(data, dict) else None
    if isinstance(children, list):
        for child in children:
            if isinstance(child, dict) and child.get("id"):
                return str(child["id"])
    if isinstance(profile, dict) and profile.get("id"):
        return str(profile["id"])
    raise CdzError(
        "В ответе профиля нет id ученика. Укажи PROFILE_ID в .env."
    )


def load_config(*, allow_refresh: bool = True) -> Config:
    """Загрузить конфиг, сериализуя автообновление токена."""
    with _CONFIG_LOCK:
        return _load_config(allow_refresh=allow_refresh)


def _load_config(*, allow_refresh: bool = True) -> Config:
    token = get_env("MESH_TOKEN") or get_env("MESH_JWT_TOKEN")
    if not token:
        raise CdzError(
            "В .env не найден MESH_TOKEN.\n"
            "Открой ссылку, войди в МЭШ и скопируй токен:\n"
            f"{MESH_REFRESH_LINK}"
        )
    token = validate_auth_token(token, "MESH_TOKEN")
    payload = jwt_payload(token)
    seconds_left = token_seconds_left(token)
    if (
        seconds_left is not None
        and seconds_left <= TOKEN_REFRESH_MARGIN_SECONDS
    ):
        if allow_refresh:
            logger.info(
                "MESH_TOKEN истекает через %s с — обновляю", seconds_left
            )
            try:
                profile_hint = (
                    extract_profile_id(payload)
                    or get_env("PROFILE_ID")
                    or get_env("MESH_STUDENT_ID")
                )
                token = refresh_mesh_token(token, profile_id=profile_hint)
                update_env_file({"MESH_TOKEN": token})
                os.environ["MESH_TOKEN"] = token
                payload = jwt_payload(token)
                seconds_left = token_seconds_left(token)
                print(
                    "Токен MESH_TOKEN автоматически обновлён "
                    f"(действует до {token_expiry_text(token)})."
                )
            except CdzError as exc:
                if seconds_left <= 30:
                    raise CdzError(
                        f"{exc}\n"
                        f"Ссылка для получения токена: {MESH_REFRESH_LINK}"
                    ) from exc
                logger.warning("%s", exc)
                print(f"⚠ {exc}")
        elif seconds_left <= 30:
            raise CdzError(
                "Токен MESH_TOKEN истёк. Открой ссылку, войди в МЭШ и "
                "скопируй новый токен:\n"
                f"{MESH_REFRESH_LINK}"
            )
        else:
            logger.warning(
                "MESH_TOKEN скоро истечёт (через %s с); "
                "автообновление отключено",
                seconds_left,
            )

    exp = payload.get("exp")
    if exp and int(exp) <= int(time.time()) + 30:
        raise CdzError(
            "Токен MESH_TOKEN истёк. Открой ссылку, войди в МЭШ и "
            "скопируй новый токен:\n"
            f"{MESH_REFRESH_LINK}"
        )

    person_id = extract_person_id(payload) or get_env("PERSON_ID")
    if not person_id:
        raise CdzError(
            "Не удалось определить PERSON_ID из токена. "
            "Укажи PERSON_ID в .env (обычно claim msh)."
        )

    profile_id = (
        extract_profile_id(payload)
        or get_env("PROFILE_ID")
        or get_env("MESH_STUDENT_ID")
    )
    if not profile_id:
        profile_id = fetch_profile_id_from_token(token)

    logger.info(
        "Конфигурация: profile_id=%s, person_id=%s, токен до %s",
        profile_id,
        person_id,
        token_expiry_text(token),
    )
    return Config(
        token=token,
        profile_id=str(profile_id),
        person_id=str(person_id),
    )


# ---------------------------------------------------------------------------
# HTTP-клиенты дневника и библиотеки
# ---------------------------------------------------------------------------


def make_session(token: str) -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    session.cookies.set("auth_token", token, domain=".mos.ru", path="/")
    session.cookies.set("aupd_token", token, domain=".mos.ru", path="/")
    logger.debug("HTTP-сессия создана, cookies: %s", len(session.cookies))
    return session


def diary_headers(cfg: Config) -> dict[str, str]:
    return {
        "Accept": "application/json, text/plain, */*",
        "Authorization": f"Bearer {cfg.token}",
        "Auth-Token": cfg.token,
        "Profile-Id": cfg.profile_id,
        "x-mes-subsystem": "familymp",
        "client-type": "diary-mobile",
        "User-Agent": USER_AGENT,
    }


def check_response(resp: requests.Response, what: str) -> None:
    if resp.ok:
        return
    text = (resp.text or "").strip()
    if len(text) > 500:
        text = text[:500] + "..."
    raise CdzError(f"{what}: HTTP {resp.status_code}\n{text}")


def fetch_events(
    session: requests.Session, cfg: Config, date_from: date, date_to: date
) -> list[dict[str, Any]]:
    headers = diary_headers(cfg)
    headers.update(
        {
            "X-Mes-Role": "student",
            "x-mes-subsystem": "familyweb",
            "Referer": "https://school.mos.ru/diary/schedules/day",
        }
    )
    params = {
        "person_ids": cfg.person_id,
        "begin_date": date_from.isoformat(),
        "end_date": date_to.isoformat(),
        "expand": "homework,materials,marks",
        "source_types": "PLAN",
    }
    resp = session.get(EVENTS_URL, headers=headers, params=params, timeout=30)
    check_response(resp, "Не удалось получить расписание из дневника")
    return resp.json().get("response") or []


def fetch_lesson(
    session: requests.Session, cfg: Config, event_id: int
) -> dict[str, Any] | None:
    try:
        resp = session.get(
            LESSON_URL.format(event_id=event_id),
            headers=diary_headers(cfg),
            params={"student_id": cfg.profile_id},
            timeout=30,
        )
        if not resp.ok:
            return None
        return resp.json()
    except requests.RequestException:
        return None


def is_cdz_material(material: dict[str, Any]) -> bool:
    material_type = str(material.get("type") or "").lower()
    type_name = str(material.get("type_name") or "").lower()
    sub_type = str(material.get("sub_type") or "").lower()
    title = str(material.get("title") or "").lower()
    action = str(material.get("action_name") or "").lower()

    return (
        "test" in material_type
        or "test" in sub_type
        or "тест" in type_name
        or "цдз" in title
        or "тест" in title
        or action == "пройти"
    )


def collect_cdz(
    session: requests.Session,
    cfg: Config,
    date_from: date,
    date_to: date,
    workers: int = 12,
) -> list[CdzItem]:
    logger.info(
        "Получаю ЦДЗ из дневника за %s — %s", date_from, date_to
    )
    events = fetch_events(session, cfg, date_from, date_to)
    if not events:
        logger.info("Событий дневника за период не найдено")
        return []

    events_with_homework = [
        event
        for event in events
        if event.get("homework")
        and (event["homework"].get("materials") is not None
             or "materials" not in event["homework"])
    ]
    raw_items: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = []

    with ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
        futures = {
            executor.submit(fetch_lesson, session, cfg, int(event["id"])): event
            for event in events_with_homework
        }
        for future in as_completed(futures):
            event = futures[future]
            detail = future.result()
            if not detail:
                continue
            for homework in detail.get("lesson_homeworks") or []:
                for material in homework.get("additional_materials") or []:
                    if is_cdz_material(material):
                        raw_items.append((event, homework, material))

    # В расписании одно и то же ДЗ иногда встречается в двух соседних уроках.
    seen: set[tuple[int, str]] = set()
    result: list[CdzItem] = []
    for event, homework, material in raw_items:
        homework_entry_id = (
            homework.get("homework_entry_id")
            or homework.get("homework_entry_student_id")
            or 0
        )
        material_uuid = material.get("uuid") or ""
        if not homework_entry_id or not material_uuid:
            continue
        key = (int(homework_entry_id), str(material_uuid))
        if key in seen:
            continue
        seen.add(key)

        result.append(
            CdzItem(
                index=0,
                event_date=str(event.get("start_at") or "")[:10],
                subject=str(event.get("subject_name") or "Без предмета"),
                title=str(material.get("title") or "ЦДЗ"),
                homework_entry_id=int(homework_entry_id),
                material_uuid=str(material_uuid),
                description=str(homework.get("homework") or ""),
                event_id=int(event["id"]) if event.get("id") else None,
            )
        )

    result.sort(key=lambda item: (item.event_date, item.subject, item.title))
    for index, item in enumerate(result, start=1):
        item.index = index
    logger.info("Найдено ЦДЗ: %s", len(result))
    return result


def shorten_text(text: str, width: int) -> str:
    if width <= 0:
        return ""
    return text if len(text) <= width else text[: width - 1] + "…"


def progress_columns(
    summary: dict[str, Any] | None,
) -> tuple[str, str, str]:
    """Строки «Попытки», «Баллы» и «Статус» для таблицы list."""
    if not summary:
        return "—", "—", "нет данных"
    used = _int_or_none(summary.get("attempts_used"))
    limit = _int_or_none(summary.get("attempts_max"))
    if used is None:
        attempts = "—"
    elif limit:
        attempts = f"{used}/{limit}"
    else:
        attempts = str(used)

    got = _int_or_none(summary.get("best_got"))
    maximum = _int_or_none(summary.get("best_max"))
    if got is None or maximum is None:
        got = _int_or_none(summary.get("last_got"))
        maximum = _int_or_none(summary.get("last_max"))
    score = (
        f"{got}/{maximum}"
        if got is not None and maximum is not None
        else "—"
    )
    status = str(summary.get("status_text") or "нет данных")
    return attempts, score, status


def print_cdz_list(
    items: Iterable[CdzItem],
    progress: dict[tuple[int, str], dict[str, Any]] | None = None,
) -> None:
    item_list = list(items)
    if progress is None:
        print(f"\n{'№':>3}  {'Дата':<10}  {'Предмет':<34}  ЦДЗ")
        print("-" * 100)
        for item in item_list:
            subject = shorten_text(item.subject, 34)
            print(
                f"{item.index:>3}  {item.event_date:<10}  "
                f"{subject:<34}  {item.title}"
            )
    else:
        print(
            f"\n{'№':>3}  {'Дата':<10}  {'Предмет':<26}  "
            f"{'ЦДЗ':<38}  {'Попытки':>7}  {'Баллы':>9}  Статус"
        )
        print("-" * 128)
        for item in item_list:
            attempts, score, status = progress_columns(
                progress.get(
                    (item.homework_entry_id, item.material_uuid)
                )
            )
            print(
                f"{item.index:>3}  {item.event_date:<10}  "
                f"{shorten_text(item.subject, 26):<26}  "
                f"{shorten_text(item.title, 38):<38}  "
                f"{attempts:>7}  {score:>9}  {status}"
            )
    if not item_list:
        print("ЦДЗ не найдено.")
        print("Попробуй увеличить период: --from 2026-12-01 --to 2026-12-31")


def choose_item(items: list[CdzItem], index: int | None = None) -> CdzItem:
    if not items:
        raise CdzError("ЦДЗ не найдено за выбранный период.")
    if index is not None:
        for item in items:
            if item.index == index:
                return item
        raise CdzError(f"Нет ЦДЗ с номером {index}. Всего найдено: {len(items)}.")

    while True:
        raw = input("\nВведи номер ЦДЗ (Enter — выйти): ").strip()
        if not raw:
            raise KeyboardInterrupt
        if not raw.isdigit():
            print("Нужен номер из списка.")
            continue
        number = int(raw)
        for item in items:
            if item.index == number:
                return item
        print(f"Нет ЦДЗ с номером {number}.")


def find_item_by_ids(
    items: list[CdzItem], homework_id: int, material_id: str
) -> CdzItem:
    for item in items:
        if (
            item.homework_entry_id == int(homework_id)
            and item.material_uuid == material_id
        ):
            return item
    raise CdzError(
        "Указанное ЦДЗ не найдено в дневнике за выбранный период. "
        "Проверь --homework-id/--material-id или расширь период."
    )


# ---------------------------------------------------------------------------
# Запуск ЦДЗ в библиотеке
# ---------------------------------------------------------------------------


def resolve_player_url(
    session: requests.Session, cfg: Config, item: CdzItem
) -> dict[str, Any]:
    launch = session.get(
        LAUNCH_URL,
        headers=diary_headers(cfg),
        params={
            "homework_entry_id": item.homework_entry_id,
            "material_id": item.material_uuid,
        },
        allow_redirects=False,
        timeout=30,
    )

    target = (launch.text or "").strip()
    if not target.startswith("http"):
        target = launch.headers.get("Location", "").strip()
    if not target.startswith("http"):
        check_response(launch, "Дневник не выдал ссылку на запуск ЦДЗ")
        raise CdzError(
            "Дневник не выдал ссылку на запуск ЦДЗ. "
            f"Ответ сервера: {(launch.text or '')[:300]}"
        )

    player_resp = session.get(
        target.replace("/v1/launch", "/v1/url"), timeout=30
    )
    check_response(player_resp, "Лаунчер не выдал ссылку на ЦДЗ")
    player_url = (player_resp.text or "").strip()

    if "activityId=" not in player_url:
        raise CdzError(
            "Лаунчер вернул неожиданный ответ:\n" + player_url[:500]
        )

    query = urllib.parse.parse_qs(urllib.parse.urlparse(player_url).query)
    params = {key: values[0] for key, values in query.items() if values}

    challenge_match = re.search(
        r"/exam/challenge/(\d+)", params.get("activityId", "")
    )
    if not challenge_match:
        raise CdzError("Не удалось определить id ЦДЗ из ответа лаунчера.")

    params["challenge_id"] = challenge_match.group(1)
    params["player_url"] = player_url
    return params


def authenticate_uchebnik(
    session: requests.Session, cfg: Config
) -> UchebnikSession:
    state = "cdz-" + uuid.uuid4().hex
    auth_url = OAUTH_URL.format(state=state)
    logger.debug("OAuth: запрос к %s", auth_url[:80])

    resp = session.get(auth_url, timeout=30)
    logger.debug(
        "OAuth: статус %s, редиректов %s", resp.status_code, len(resp.history)
    )
    check_response(resp, "Ошибка OAuth-авторизации в библиотеке МЭШ")

    code = None
    candidates = [resp.url or ""] + [
        h.headers.get("Location", "") for h in resp.history
    ]
    candidates.append(resp.text or "")
    for candidate in candidates:
        match = re.search(
            r"code=([a-f0-9-]+)", urllib.parse.unquote(candidate)
        )
        if match:
            code = match.group(1)
            logger.debug("OAuth: найден code=%s...", code[:8])
            break

    if not code:
        logger.debug("OAuth: code не найден, итоговый URL: %s", resp.url)
        for history in resp.history:
            logger.debug(
                "OAuth redirect: %s -> %s",
                history.status_code,
                history.headers.get("Location", "")[:100],
            )
        raise CdzError(
            "Не удалось получить OAuth-код. Возможно, токен МЭШ не подходит "
            "для библиотеки uchebnik.mos.ru."
        )

    callback = session.get(
        CALLBACK_URL,
        params={"code": code, "state": state, "rgn": "77"},
        timeout=30,
    )
    check_response(callback, "Ошибка обмена OAuth-кода на токен библиотеки")

    data = callback.json()
    token = data.get("accessTokenEom")
    if not token:
        raise CdzError(
            "В ответе библиотеки нет accessTokenEom:\n"
            + json.dumps(data, ensure_ascii=False)[:500]
        )

    payload = jwt_payload(token)
    profile_id = data.get("profileId")
    if not profile_id:
        profiles = payload.get("prf") or []
        if profiles:
            profile_id = profiles[0].get("id")
    user_id = data.get("userId") or payload.get("sub") or payload.get("usr")

    if not profile_id or not user_id:
        raise CdzError(
            "Не удалось определить profile_id/user_id для webtests API."
        )

    logger.info(
        "Авторизация в библиотеке выполнена: profile_id=%s, user_id=%s, "
        "токен до %s",
        profile_id,
        user_id,
        token_expiry_text(str(token)),
    )
    return UchebnikSession(
        token=str(token),
        profile_id=str(profile_id),
        user_id=str(user_id),
    )


def test_headers(auth: UchebnikSession) -> dict[str, str]:
    try:
        profile_id_value: int | str = int(auth.profile_id)
    except ValueError:
        profile_id_value = auth.profile_id

    return {
        "Authorization": f"Bearer {auth.token}",
        "Profile-Id": auth.profile_id,
        "User-Id": auth.user_id,
        "Profile": json.dumps(
            {"id": profile_id_value, "type": "student"},
            ensure_ascii=False,
        ),
        "X-Mes-Subsystem": "testw",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
        "Origin": UCHEBNIK_BASE,
    }


def refresh_uchebnik_session(
    session: requests.Session, auth: UchebnikSession
) -> UchebnikSession:
    """Обновить accessTokenEom (живёт 15 минут) без повторного OAuth."""
    logger.info("Обновляю токен библиотеки (accessTokenEom)")
    resp = session.post(
        EOM_REFRESH_URL,
        headers={
            **test_headers(auth),
            "Content-Type": "application/json",
        },
        data=b"null",
        timeout=30,
    )
    check_response(resp, "Не удалось обновить токен библиотеки")
    try:
        data = resp.json()
    except ValueError as exc:
        raise CdzError(
            "Обновление токена библиотеки вернуло не JSON."
        ) from exc
    new_token = data.get("accessTokenEom")
    if not new_token:
        raise CdzError(
            "В ответе обновления нет accessTokenEom. Выполни вход заново."
        )
    auth.token = str(new_token)
    if data.get("profileId"):
        auth.profile_id = str(data["profileId"])
    if data.get("userId"):
        auth.user_id = str(data["userId"])
    logger.info(
        "Токен библиотеки обновлён, действует до %s",
        token_expiry_text(auth.token),
    )
    return auth


def ensure_uchebnik_token(
    session: requests.Session,
    auth: UchebnikSession,
    *,
    min_ttl: int = EOM_REFRESH_MARGIN_SECONDS,
) -> None:
    seconds_left = token_seconds_left(auth.token)
    if seconds_left is None or seconds_left > min_ttl:
        return
    try:
        refresh_uchebnik_session(session, auth)
    except CdzError as exc:
        logger.warning("Не удалось обновить токен библиотеки: %s", exc)
        if seconds_left <= 0:
            raise


def get_challenge_info(
    session: requests.Session, auth: UchebnikSession, challenge_id: str
) -> dict[str, Any] | None:
    ensure_uchebnik_token(session, auth)
    url = f"{UCHEBNIK_BASE}/webtests/exam/rest/secure/challenge/{challenge_id}/info"
    logger.debug("GET %s", url)
    resp = session.get(url, headers=test_headers(auth), timeout=30)
    if resp.status_code == 401:
        refresh_uchebnik_session(session, auth)
        resp = session.get(url, headers=test_headers(auth), timeout=30)
    logger.debug("info: HTTP %s", resp.status_code)
    if not resp.ok:
        logger.debug("info: ответ %s", (resp.text or "")[:200])
        return None
    try:
        return resp.json()
    except ValueError:
        return None


def start_attempt(
    session: requests.Session,
    auth: UchebnikSession,
    challenge_id: str,
    player: dict[str, Any],
) -> dict[str, Any]:
    body = {
        "actorParam": player.get("actor", ""),
        "registrationParam": player.get("registration", ""),
        "activityIdParam": player.get("activityId", ""),
        "resultOverviewUrl": (
            f"{UCHEBNIK_BASE}/exam/challenge/{challenge_id}/attempt/{{attemptId}}"
        ),
        "resultManagementUrl": (
            f"{UCHEBNIK_BASE}/exam/challenge/{challenge_id}/context/"
            "{assignmentContextId}/attempt/{attemptId}"
        ),
        "context": player.get("context", ""),
        "contextCorrupted": False,
    }
    url = (
        f"{UCHEBNIK_BASE}/webtests/exam/rest/secure/challenge/"
        f"{challenge_id}/start-attempt"
    )
    logger.debug(
        "start-attempt: challenge_id=%s, activityId=%s",
        challenge_id,
        str(body.get("activityIdParam", ""))[:80],
    )
    ensure_uchebnik_token(session, auth)
    resp = session.post(
        url,
        headers=test_headers(auth),
        json=body,
        timeout=30,
    )
    if resp.status_code == 401:
        refresh_uchebnik_session(session, auth)
        resp = session.post(
            url, headers=test_headers(auth), json=body, timeout=30
        )
    if not resp.ok:
        logger.warning(
            "start-attempt HTTP %s: %s",
            resp.status_code,
            (resp.text or "")[:500],
        )
    check_response(resp, "Не удалось начать попытку прохождения ЦДЗ")

    data = resp.json()
    attempt_id = data.get("challenge_attempt_id") or data.get("id")
    if not attempt_id:
        logger.error(
            "start-attempt: сервер не вернул id попытки: %s",
            json.dumps(data, ensure_ascii=False)[:500],
        )
        raise CdzError(
            "Сервер не вернул id попытки:\n"
            + json.dumps(data, ensure_ascii=False)[:500]
        )
    logger.info(
        "Попытка запущена: challenge_id=%s, attempt_id=%s",
        challenge_id,
        attempt_id,
    )
    data.setdefault("challenge_attempt_id", attempt_id)
    return data


def complete_attempt(
    session: requests.Session,
    auth: UchebnikSession,
    challenge_id: str,
) -> dict[str, Any] | None:
    ensure_uchebnik_token(session, auth)
    url = (
        f"{UCHEBNIK_BASE}/webtests/exam/rest/secure/challenge/"
        f"{challenge_id}/complete_attempt"
    )
    resp = session.post(
        url,
        headers={**test_headers(auth), "Content-Type": "application/json"},
        json={"challenge_id": challenge_id},
        timeout=30,
    )
    if resp.status_code == 401:
        refresh_uchebnik_session(session, auth)
        resp = session.post(
            url,
            headers={**test_headers(auth), "Content-Type": "application/json"},
            json={"challenge_id": challenge_id},
            timeout=30,
        )
    if not resp.ok:
        logger.warning(
            "complete_attempt HTTP %s: %s",
            resp.status_code,
            (resp.text or "")[:1000],
        )
        print(f"⚠ Не удалось завершить попытку: HTTP {resp.status_code}")
        print((resp.text or "")[:1000])
        return None
    logger.info("Попытка завершена: challenge_id=%s", challenge_id)
    try:
        return resp.json()
    except ValueError:
        return {}


# ---------------------------------------------------------------------------
# Автоматический подбор ответов по уже выполненным попыткам
# ---------------------------------------------------------------------------


def api_get_json(
    session: requests.Session,
    auth: UchebnikSession,
    url: str,
    what: str,
    *,
    allow_forbidden: bool = False,
) -> dict[str, Any] | None:
    ensure_uchebnik_token(session, auth)
    logger.debug("GET %s", url)
    resp = session.get(url, headers=test_headers(auth), timeout=30)
    if resp.status_code == 401:
        refresh_uchebnik_session(session, auth)
        resp = session.get(url, headers=test_headers(auth), timeout=30)
    if resp.status_code == 403:
        body = re.sub(r"\s+", " ", (resp.text or "")).strip()[:300]
        logger.info(
            "%s: HTTP 403%s",
            what,
            f": {body}" if body else "",
        )
        if allow_forbidden:
            return None
    check_response(resp, what)
    try:
        data = resp.json()
    except ValueError as exc:
        raise CdzError(f"{what}: сервер вернул не JSON.") from exc
    return data if isinstance(data, dict) else None


def fetch_my_assignment(
    session: requests.Session,
    auth: UchebnikSession,
    challenge_id: str,
) -> dict[str, Any] | None:
    data = api_get_json(
        session,
        auth,
        ASSIGNMENTS_MY_URL.format(challenge_id=challenge_id),
        "Не удалось получить назначение ЦДЗ",
        allow_forbidden=True,
    )
    if not data:
        return None
    assignment = data.get("assignment")
    return assignment if isinstance(assignment, dict) else None


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def fetch_my_attempts_overview(
    session: requests.Session,
    auth: UchebnikSession,
    challenge_id: str,
) -> dict[str, Any]:
    """Получить попытки и лимиты ЦДЗ без создания новой попытки."""
    empty: dict[str, Any] = {
        "attempts": [],
        "context_id": None,
        "used_amount_attempt": None,
        "max_amount_attempt": None,
    }
    assignment = fetch_my_assignment(session, auth, challenge_id)
    if not assignment:
        return empty
    context_id = assignment.get("assignment_context_id")
    if not context_id:
        return empty

    data = api_get_json(
        session,
        auth,
        CONTEXT_RESULT_URL.format(context_id=context_id),
        "Не удалось получить историю попыток ЦДЗ",
    )
    empty["context_id"] = _int_or_none(context_id)
    if not data:
        return empty

    for user_result in data.get("user_results") or []:
        if str(user_result.get("assignment_context_id")) != str(context_id):
            continue
        attempts = user_result.get("attempts") or []
        return {
            "attempts": [a for a in attempts if isinstance(a, dict)],
            "context_id": _int_or_none(context_id),
            "used_amount_attempt": _int_or_none(
                user_result.get("used_amount_attempt")
            ),
            "max_amount_attempt": _int_or_none(
                user_result.get("max_amount_attempt")
            ),
        }
    return empty


def fetch_my_attempts(
    session: requests.Session,
    auth: UchebnikSession,
    challenge_id: str,
) -> tuple[list[dict[str, Any]], int | None]:
    overview = fetch_my_attempts_overview(session, auth, challenge_id)
    return overview["attempts"], overview["context_id"]


def summarize_attempts(
    attempts: list[dict[str, Any]],
    *,
    used_amount_attempt: int | None = None,
    max_amount_attempt: int | None = None,
    open_attempt_id: Any = None,
    open_attempt_started_at: str | None = None,
    number_of_attempt: int | None = None,
) -> dict[str, Any]:
    """Свести попытки ЦДЗ: количество, баллы и статус."""
    completed = [a for a in attempts if a.get("complete_attempt")]
    open_attempts = [a for a in attempts if not a.get("complete_attempt")]
    open_id = _int_or_none(open_attempt_id)
    if open_attempt_id is not None and open_id is None:
        open_id = open_attempt_id

    scored: list[tuple[float, int, int, dict[str, Any]]] = []
    for attempt in completed:
        got = _int_or_none(attempt.get("got_score"))
        maximum = _int_or_none(attempt.get("max_score"))
        if got is None or maximum is None:
            continue
        ratio = got / maximum if maximum else 0.0
        scored.append((ratio, got, maximum, attempt))

    best_got: int | None = None
    best_max: int | None = None
    if scored:
        _ratio, best_got, best_max, _attempt = max(
            scored,
            key=lambda item: (
                item[0],
                item[1],
                _int_or_none(item[3].get("attempt_num")) or 0,
            ),
        )

    last_got: int | None = None
    last_max: int | None = None
    last_attempt: dict[str, Any] | None = None
    if completed:
        last_attempt = max(
            completed,
            key=lambda attempt: (
                str(attempt.get("complete_attempt") or ""),
                _int_or_none(attempt.get("attempt_num")) or 0,
            ),
        )
        last_got = _int_or_none(last_attempt.get("got_score"))
        last_max = _int_or_none(last_attempt.get("max_score"))

    used = _int_or_none(used_amount_attempt)
    if used is None:
        used = len(attempts)
    else:
        used = max(used, len(attempts))
    started = _int_or_none(number_of_attempt)
    if started is not None:
        used = max(used, started)
    max_attempts = _int_or_none(max_amount_attempt)
    if max_attempts is not None and max_attempts <= 0:
        max_attempts = None

    open_count = len(open_attempts)
    if open_id is not None:
        open_count = max(open_count, 1)
    if open_count:
        status, status_text = "open", "открыта"
    elif completed:
        status, status_text = "completed", "выполнено"
    else:
        status, status_text = "none", "нет попыток"

    return {
        "attempts": attempts,
        "attempts_used": used,
        "attempts_max": max_attempts,
        "completed_count": len(completed),
        "open_count": open_count,
        "open_attempt_id": open_id,
        "open_attempt_started_at": open_attempt_started_at,
        "best_got": best_got,
        "best_max": best_max,
        "last_got": last_got,
        "last_max": last_max,
        "last_attempt_id": (
            last_attempt.get("attempt_id") if last_attempt else None
        ),
        "status": status,
        "status_text": status_text,
    }


def fetch_cdz_progress(
    session: requests.Session,
    cfg: Config,
    auth: UchebnikSession,
    item: CdzItem,
) -> dict[str, Any]:
    """Получить прогресс ЦДЗ по попыткам, не создавая новую попытку."""
    player = resolve_player_url(session, cfg, item)
    challenge_id = str(player.get("challenge_id") or "")
    if not challenge_id:
        raise CdzError("Не удалось определить challenge_id ЦДЗ.")
    overview = fetch_my_attempts_overview(session, auth, challenge_id)
    info = get_challenge_info(session, auth, challenge_id) or {}
    summary = summarize_attempts(
        overview["attempts"],
        used_amount_attempt=overview["used_amount_attempt"],
        max_amount_attempt=overview["max_amount_attempt"],
        open_attempt_id=info.get("last_attempt_id"),
        open_attempt_started_at=info.get("last_attempt_started_at"),
        number_of_attempt=info.get("number_of_attempt"),
    )
    summary["challenge_id"] = challenge_id
    return summary


def collect_cdz_progress(
    session: requests.Session,
    cfg: Config,
    auth: UchebnikSession,
    items: Iterable[CdzItem],
    workers: int = 6,
) -> dict[tuple[int, str], dict[str, Any]]:
    """Собрать баллы и статусы попыток по списку ЦДЗ.

    Ошибка по отдельному ЦДЗ не прерывает загрузку остальных: для него
    прогресс просто останется неизвестным.
    """
    item_list = list(items)
    result: dict[tuple[int, str], dict[str, Any]] = {}
    if not item_list:
        return result

    def load(
        item: CdzItem,
    ) -> tuple[CdzItem, dict[str, Any] | None]:
        try:
            return item, fetch_cdz_progress(session, cfg, auth, item)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Не удалось получить прогресс ЦДЗ «%s»: %s",
                item.title,
                exc,
            )
            return item, None

    worker_count = max(1, min(workers, len(item_list)))
    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        futures = [executor.submit(load, item) for item in item_list]
        for future in as_completed(futures):
            item, summary = future.result()
            if summary is not None:
                result[
                    (item.homework_entry_id, item.material_uuid)
                ] = summary
    return result


def fetch_attempt_result(
    session: requests.Session,
    auth: UchebnikSession,
    challenge_id: str,
    attempt_id: Any,
) -> dict[str, Any] | None:
    return api_get_json(
        session,
        auth,
        ATTEMPT_RESULT_URL.format(
            challenge_id=challenge_id,
            attempt_id=attempt_id,
        ),
        "Не удалось получить результаты попытки",
        allow_forbidden=True,
    )


def fetch_task_answers(
    session: requests.Session,
    auth: UchebnikSession,
    challenge_id: str,
    attempt_id: Any,
) -> dict[str, Any] | None:
    """Резервный read-only ответ по заданиям попытки."""
    query = urllib.parse.urlencode(
        {
            "challenge_id": str(challenge_id),
            "challenge_attempt_id": str(attempt_id),
        }
    )
    return api_get_json(
        session,
        auth,
        f"{TASK_ANSWERS_URL}?{query}",
        "Не удалось получить ответы попытки",
        allow_forbidden=True,
    )


# ---------------------------------------------------------------------------
# Ответы из preview-режима платформы
# ---------------------------------------------------------------------------


def normalize_title(value: str) -> str:
    """Привести название ЦДЗ к виду для точного сравнения."""
    text = str(value or "").lower().replace("ё", "е")
    for quote in ('"', "'", "«", "»", "“", "”", "„", "‟", "`"):
        text = text.replace(quote, "")
    text = re.sub(r"\s+", " ", text).strip()
    return text.rstrip(" .")


def _is_test_specification(item: dict[str, Any]) -> bool:
    type_name = str(item.get("type") or item.get("alias") or "").lower()
    compact = re.sub(r"[_-]", "", type_name)
    return compact == "testspecification" or (
        "test" in compact and "spec" in compact
    )


def find_test_specifications(
    session: requests.Session,
    auth: UchebnikSession,
    title: str,
    *,
    subject_ids: Iterable[Any] | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Найти в библиотеке спецификации с точно таким же названием."""
    wanted = normalize_title(title)
    if not wanted:
        return []

    subjects = {str(value) for value in (subject_ids or [])}
    queries = [str(title).strip()]
    compact = re.sub(r"\s+", " ", str(title)).strip()
    if compact and compact not in queries:
        queries.append(compact)
    if compact.lower().startswith("спо. "):
        queries.append(compact[5:].strip())

    found: dict[str, dict[str, Any]] = {}
    for query in queries:
        try:
            data = fetch_library_materials(
                session, auth, search=query, per_page=limit
            )
        except CdzError as exc:
            print(f"⚠ Поиск в библиотеке не удался: {exc}")
            continue

        for item in data.get("data") or []:
            if not isinstance(item, dict) or not _is_test_specification(item):
                continue
            name = item.get("name") or item.get("title") or ""
            if normalize_title(name) != wanted:
                continue
            spec_subjects = {
                str(value) for value in (item.get("subject_program_ids") or [])
            }
            if subjects and spec_subjects and not (subjects & spec_subjects):
                continue
            spec_id = str(item.get("id") or "")
            if spec_id:
                found[spec_id] = item
        if found:
            break

    def rank(item: dict[str, Any]) -> tuple[int, int, str]:
        tags = {
            str(tag.get("name") or "").lower()
            for tag in (item.get("tags") or [])
            if isinstance(tag, dict)
        }
        spec_subjects = {
            str(value) for value in (item.get("subject_program_ids") or [])
        }
        subject_rank = 0 if subjects and (subjects & spec_subjects) else 1
        tag_rank = 0 if "цдз" in tags else 1
        return (subject_rank, tag_rank, str(item.get("id") or ""))

    return sorted(found.values(), key=rank)


def _has_answer_value(value: Any) -> bool:
    """Проверить, что поле ответа не пустая заглушка."""
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    if isinstance(value, dict):
        return any(
            key != "@answer_type" and _has_answer_value(item)
            for key, item in value.items()
        )
    if isinstance(value, (list, tuple, set)):
        return any(_has_answer_value(item) for item in value)
    return bool(value)


def _task_result_id(task: dict[str, Any]) -> str:
    for key in ("id", "challenge_task_id", "task_id"):
        value = task.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _looks_like_result_task(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    if "challenge_tasks" in value or "tasks" in value:
        return False
    keys = set(value)
    if keys & {
        "answer_feedback",
        "correct_answer",
        "right_answer",
        "reference_right_answer",
        "user_answer",
    }:
        return True
    return bool(
        keys & {"id", "challenge_task_id", "task_id"}
        and keys & {"answer", "question_elements"}
    )


def _iter_result_tasks(result: Any) -> list[dict[str, Any]]:
    """Достать задания из результата попытки в разных формах ответа API."""
    tasks: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_containers: set[int] = set()

    def add_task(task: dict[str, Any]) -> bool:
        if not _looks_like_result_task(task):
            return False
        task_id = _task_result_id(task)
        if task_id:
            if task_id in seen_ids:
                return True
            seen_ids.add(task_id)
        tasks.append(task)
        return True

    def walk(node: Any, depth: int = 0) -> None:
        if depth > 5 or not isinstance(node, (dict, list)):
            return
        node_id = id(node)
        if node_id in seen_containers:
            return
        seen_containers.add(node_id)
        if isinstance(node, list):
            for item in node:
                if isinstance(item, dict):
                    if not add_task(item):
                        walk(item, depth + 1)
                elif isinstance(item, list):
                    walk(item, depth + 1)
            return
        if add_task(node):
            return
        for key, value in node.items():
            if key in ("answer", "answer_feedback", "user_answer"):
                continue
            if isinstance(value, (dict, list)):
                if (
                    isinstance(value, dict)
                    and str(key).isdigit()
                    and _looks_like_result_task(value)
                    and not _task_result_id(value)
                ):
                    patched = dict(value)
                    patched["id"] = key
                    add_task(patched)
                else:
                    walk(value, depth + 1)

    walk(result)
    return tasks


def _preview_candidate_payloads(
    task: dict[str, Any],
) -> list[tuple[dict[str, Any], str, bool]]:
    """Кандидаты правильного ответа из preview-результата."""
    candidates: list[tuple[dict[str, Any], str, bool]] = []
    feedback = task.get("answer_feedback")
    if not isinstance(feedback, dict):
        feedback = {}
    correct = feedback.get("correct_answer")
    if isinstance(correct, dict) and _has_answer_value(correct):
        candidates.append((correct, "answer_feedback.correct_answer", True))

    task_correct = task.get("correct_answer")
    if isinstance(task_correct, dict) and _has_answer_value(task_correct):
        candidates.append((task_correct, "correct_answer", False))

    answer = task.get("answer")
    if not isinstance(answer, dict):
        answer = {}
    for key in ("right_answer", "reference_right_answer"):
        value = answer.get(key)
        if isinstance(value, dict) and _has_answer_value(value):
            candidates.append((value, f"answer.{key}", False))
    for key in ("right_answer", "reference_right_answer"):
        value = task.get(key)
        if isinstance(value, dict) and _has_answer_value(value):
            candidates.append((value, f"task.{key}", False))
    return candidates


def create_preview_target(
    session: requests.Session,
    auth: UchebnikSession,
    spec_id: Any,
    *,
    preview_mode: str = PREVIEW_MODE,
) -> tuple[str, dict[str, str]] | None:
    """Создать preview-чемпионат и вернуть его id и параметры страницы."""
    if preview_mode not in PREVIEW_MODES:
        raise CdzError(f"Неизвестный preview-режим: {preview_mode}")
    ensure_uchebnik_token(session, auth)
    url = PREVIEW_URL.format(spec_id=spec_id)
    params = {"mode": preview_mode}
    resp = session.get(
        url,
        headers=test_headers(auth),
        params=params,
        timeout=60,
        allow_redirects=False,
    )
    if resp.status_code == 401:
        refresh_uchebnik_session(session, auth)
        resp = session.get(
            url,
            headers=test_headers(auth),
            params=params,
            timeout=60,
            allow_redirects=False,
        )
    if resp.status_code not in (301, 302, 303, 307, 308):
        print(
            f"⚠ Preview спецификации {spec_id}: HTTP {resp.status_code}"
        )
        return None

    location = urllib.parse.urljoin(
        UCHEBNIK_BASE, resp.headers.get("Location") or ""
    )
    match = re.search(r"/exam/challenge/(\d+)", location)
    if not match:
        print(
            f"⚠ Preview спецификации {spec_id} вернул неожиданный адрес: "
            f"{location[:200]}"
        )
        return None

    preview_id = match.group(1)
    query = urllib.parse.parse_qs(urllib.parse.urlparse(location).query)
    params = {
        key: values[0] for key, values in query.items() if values
    }
    player = {
        "actor": params.get("actor", ""),
        "registration": params.get("registration", ""),
        "activityId": params.get("activityId")
        or f"{UCHEBNIK_BASE}/exam/challenge/{preview_id}",
        "context": params.get("context", ""),
    }
    logger.debug(
        "Preview target: spec_id=%s, preview_id=%s, параметры адреса: %s",
        spec_id,
        preview_id,
        ", ".join(sorted(params)) or "нет",
    )
    return preview_id, player


def create_preview_challenge(
    session: requests.Session,
    auth: UchebnikSession,
    spec_id: Any,
    *,
    preview_mode: str = PREVIEW_MODE,
) -> str | None:
    """Создать preview-чемпионат по спецификации и вернуть его id."""
    target = create_preview_target(
        session, auth, spec_id, preview_mode=preview_mode
    )
    return target[0] if target else None


def start_preview_attempt(
    session: requests.Session,
    auth: UchebnikSession,
    preview_id: str,
    player: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Запустить preview-попытку с параметрами страницы, если они есть."""
    payload: dict[str, Any] = {
        "actor": "",
        "registration": "",
        "activityId": f"{UCHEBNIK_BASE}/exam/challenge/{preview_id}",
        "context": "",
    }
    for key in ("actor", "registration", "activityId", "context"):
        value = (player or {}).get(key)
        if isinstance(value, str) and value:
            payload[key] = value
    return start_attempt(session, auth, preview_id, payload)


def extract_preview_answers(
    result: dict[str, Any] | None,
    tasks_by_id: dict[str, dict[str, Any]],
    *,
    verbose: bool = True,
) -> dict[str, dict[str, Any]]:
    """Достать правильные ответы из результата preview-попытки."""
    if not result:
        return {}

    answers: dict[str, dict[str, Any]] = {}
    for task in _iter_result_tasks(result):
        task_id = _task_result_id(task)
        if not task_id:
            continue
        real_task = tasks_by_id.get(task_id)
        if not real_task:
            continue

        for candidate, source, primary in _preview_candidate_payloads(task):
            payload = dict(candidate)
            payload.setdefault(
                "@answer_type", answer_type(real_task)
            )
            ok, reason = validate_answer_payload(real_task, payload)
            if ok:
                answers[task_id] = payload
                break
            if verbose and primary:
                print(
                    f"⚠ Preview-ответ для задания {task_id} не "
                    f"подходит: {reason}."
                )
            else:
                logger.debug(
                    "Preview-ответ %s из %s не подошёл: %s",
                    task_id,
                    source,
                    reason,
                )
    return answers


def summarize_preview_result(result: dict[str, Any] | None) -> str:
    """Краткая диагностика результата preview без самих ответов."""
    if not isinstance(result, (dict, list)):
        return "результат недоступен"

    tasks = _iter_result_tasks(result)
    task_total = len(tasks)
    feedback_types: dict[str, int] = {}
    with_correct = 0
    with_right = 0
    for task in tasks:
        feedback = task.get("answer_feedback")
        if not isinstance(feedback, dict):
            feedback = {}
        feedback_type = str(feedback.get("type") or "нет")
        feedback_types[feedback_type] = (
            feedback_types.get(feedback_type, 0) + 1
        )
        if _has_answer_value(feedback.get("correct_answer")):
            with_correct += 1
        answer = task.get("answer")
        if not isinstance(answer, dict):
            answer = {}
        if (
            _has_answer_value(answer.get("right_answer"))
            or _has_answer_value(answer.get("reference_right_answer"))
            or _has_answer_value(task.get("right_answer"))
            or _has_answer_value(task.get("reference_right_answer"))
        ):
            with_right += 1
    if not task_total:
        if isinstance(result, dict):
            keys = ", ".join(sorted(str(key) for key in result.keys()))
            return f"0 заданий; ключи ответа: {keys or 'нет'}"
        return f"0 заданий; элементов списка: {len(result)}"
    feedback_text = ", ".join(
        f"{key}×{value}"
        for key, value in sorted(feedback_types.items())
    )
    return (
        f"заданий {task_total}; фидбек: {feedback_text}; "
        f"correct_answer: {with_correct}; right_answer: {with_right}"
    )


def fetch_preview_answers_with_retry(
    session: requests.Session,
    auth: UchebnikSession,
    preview_id: str,
    attempt_id: Any,
    tasks_by_id: dict[str, dict[str, Any]],
    *,
    retries: int = 3,
    retry_delay: float = 0.7,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any] | None, str]:
    """Забрать результат preview с короткими повторами."""
    last_result: dict[str, Any] | None = None
    last_summary = "результат недоступен"
    attempts_count = max(1, int(retries))
    for attempt_no in range(attempts_count):
        result = fetch_attempt_result(
            session, auth, preview_id, attempt_id
        )
        used_result: dict[str, Any] | None = result
        answers: dict[str, dict[str, Any]] = {}
        if result is not None:
            answers = extract_preview_answers(
                result, tasks_by_id, verbose=(attempt_no == 0)
            )
        if not answers:
            fallback = fetch_task_answers(
                session, auth, preview_id, attempt_id
            )
            if fallback is not None:
                fallback_answers = extract_preview_answers(
                    fallback,
                    tasks_by_id,
                    verbose=(attempt_no == 0 and result is None),
                )
                if fallback_answers:
                    answers = fallback_answers
                    used_result = fallback
                elif used_result is None:
                    used_result = fallback
        last_result = used_result
        last_summary = summarize_preview_result(last_result)
        logger.info(
            "Preview-результат %s/%s (попытка %s/%s): "
            "ответов %s; %s",
            preview_id,
            attempt_id,
            attempt_no + 1,
            attempts_count,
            len(answers),
            last_summary,
        )
        if answers:
            return answers, last_result, last_summary
        if attempt_no + 1 < attempts_count and retry_delay > 0:
            time.sleep(retry_delay)
    return {}, last_result, last_summary


@dataclass
class PreviewOracleBudget:
    """Ограничители запросов и раундов preview-oracle."""

    max_rounds: int = PREVIEW_ORACLE_MAX_ROUNDS
    max_requests: int = PREVIEW_ORACLE_MAX_REQUESTS
    rounds: int = 0
    requests: int = 0

    @property
    def remaining_requests(self) -> int:
        return max(0, self.max_requests - self.requests)

    def take_round(self) -> bool:
        if self.rounds >= self.max_rounds:
            return False
        self.rounds += 1
        return True

    def take_request(self, count: int = 1) -> bool:
        if count <= 0:
            return True
        if self.requests + count > self.max_requests:
            return False
        self.requests += count
        return True


def _validated_preview_payload(
    task: dict[str, Any], payload: Any
) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    candidate = dict(payload)
    candidate.setdefault("@answer_type", answer_type(task))
    ok, _reason = validate_answer_payload(task, candidate)
    return candidate if ok else None


def _preview_feedback_answer(
    task: dict[str, Any], feedback: Any
) -> dict[str, Any] | None:
    if not isinstance(feedback, dict):
        return None
    correct = feedback.get("correct_answer")
    if not isinstance(correct, dict) or not _has_answer_value(correct):
        return None
    return _validated_preview_payload(task, correct)


def _preview_feedback_verdict(feedback: Any) -> str:
    if not isinstance(feedback, dict):
        return "unknown"
    feedback_type = str(feedback.get("type") or "")
    correctness = str(feedback.get("correctness") or "").upper()
    if (
        feedback_type not in ("JUST_CORRECTNESS", "SHOW_CORRECT_ANSWER")
        and not correctness
    ):
        return "unknown"
    if correctness == "CORRECT":
        return "correct"
    if correctness in ("INCORRECT", "PARTIALLY_CORRECT"):
        return "wrong"
    return "unknown"


def _preview_task_verdict(task: dict[str, Any] | None) -> str:
    if not isinstance(task, dict):
        return "unknown"
    feedback = task.get("answer_feedback")
    verdict = _preview_feedback_verdict(feedback)
    if verdict != "unknown":
        return verdict
    score = task.get("score")
    max_score = task.get("max_score")
    if (
        isinstance(score, (int, float))
        and not isinstance(score, bool)
        and isinstance(max_score, (int, float))
        and not isinstance(max_score, bool)
        and max_score > 0
    ):
        return "correct" if score >= max_score else "wrong"
    if _is_task_correct(task):
        return "correct"
    return "unknown"


def auto_preview_candidates(task: dict[str, Any]) -> list[dict[str, Any]]:
    """Автоматически предложить кандидатов для single/small multiple."""
    task_type = answer_type(task)
    options = (task.get("answer") or {}).get("options") or []
    option_ids = [
        str(option.get("id"))
        for option in options
        if isinstance(option, dict)
        and option.get("id") is not None
        and str(option.get("id")).strip()
    ]
    if task_type == "answer/single":
        payloads = [
            {"@answer_type": "answer/single", "id": option_id}
            for option_id in option_ids
        ]
        return [
            payload
            for payload in payloads
            if _validated_preview_payload(task, payload) is not None
        ]

    if task_type == "answer/multiple" and (
        0 < len(option_ids) <= PREVIEW_ORACLE_MAX_MULTIPLE_OPTIONS
    ):
        unique_ids = list(dict.fromkeys(option_ids))
        payloads: list[dict[str, Any]] = []
        for size in range(1, len(unique_ids) + 1):
            for combo in combinations(unique_ids, size):
                payload = {
                    "@answer_type": "answer/multiple",
                    "ids": list(combo),
                }
                if _validated_preview_payload(task, payload) is not None:
                    payloads.append(payload)
        return payloads
    return []


def _coerce_preview_candidate(
    task: dict[str, Any], value: Any
) -> dict[str, Any] | None:
    if isinstance(value, dict):
        payload: dict[str, Any] | None = dict(value)
    elif (
        isinstance(value, (str, int, float))
        and not isinstance(value, bool)
    ):
        payload = build_answer(task, str(value).strip())
    else:
        return None
    if not isinstance(payload, dict):
        return None
    payload.setdefault("@answer_type", answer_type(task))
    ok, reason = validate_answer_payload(task, payload)
    if not ok:
        print(
            f"⚠ Preview-кандидат для задания {task.get('id')} "
            f"не подходит: {reason}."
        )
        return None
    return payload


def normalize_preview_candidates(
    tasks_by_id: dict[str, dict[str, Any]],
    raw_candidates: dict[str, Any] | None,
) -> dict[str, list[dict[str, Any]]]:
    """Проверить явные кандидаты из файла или переданного словаря."""
    normalized: dict[str, list[dict[str, Any]]] = {}
    if not raw_candidates:
        return normalized
    if not isinstance(raw_candidates, dict):
        raise CdzError("Кандидаты preview должны быть JSON-объектом.")

    for task_id in sorted(set(map(str, raw_candidates)) - set(tasks_by_id)):
        print(
            f"⚠ Preview-кандидаты: неизвестное задание {task_id} — "
            "пропускаю."
        )

    for key, raw_value in raw_candidates.items():
        task_id = str(key)
        task = tasks_by_id.get(task_id)
        if task is None:
            continue
        values = raw_value if isinstance(raw_value, list) else [raw_value]
        seen: set[str] = set()
        payloads: list[dict[str, Any]] = []
        for value in values:
            payload = _coerce_preview_candidate(task, value)
            if payload is None:
                continue
            marker = _answer_key(payload)
            if marker in seen:
                continue
            seen.add(marker)
            payloads.append(payload)
        normalized[task_id] = payloads
    return normalized


def build_preview_candidates(
    tasks_by_id: dict[str, dict[str, Any]],
    extra_candidates: dict[str, Any] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Собрать кандидатов: явные из файла, затем автоподбор."""
    explicit = normalize_preview_candidates(tasks_by_id, extra_candidates)
    candidates: dict[str, list[dict[str, Any]]] = {}
    for task_id, task in tasks_by_id.items():
        seen: set[str] = set()
        payloads: list[dict[str, Any]] = []

        def add(payload: dict[str, Any]) -> None:
            marker = _answer_key(payload)
            if marker in seen:
                return
            seen.add(marker)
            payloads.append(payload)

        for payload in explicit.get(task_id, []):
            add(payload)
        for payload in auto_preview_candidates(task):
            add(payload)
        candidates[task_id] = payloads
    return candidates


def load_preview_candidates_file(
    path: Path,
    tasks_by_id: dict[str, dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Загрузить JSON с кандидатами ответов для preview-oracle."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CdzError(
            f"Не удалось прочитать preview-кандидаты {path}: {exc}"
        ) from exc
    if isinstance(raw, dict) and isinstance(raw.get("candidates"), dict):
        raw = raw["candidates"]
    if not isinstance(raw, dict):
        raise CdzError(
            f"Файл preview-кандидатов {path} должен быть JSON-объектом "
            "вида {task_id: [кандидат, ...]}."
        )
    normalized = normalize_preview_candidates(tasks_by_id, raw)
    total = sum(len(values) for values in normalized.values())
    print(
        f"Preview-кандидаты загружены: {path} "
        f"(заданий {len(normalized)}, кандидатов {total})."
    )
    return normalized


def _coerce_oracle_candidates(
    tasks_by_id: dict[str, dict[str, Any]],
    candidates_by_task: dict[str, list[dict[str, Any]]],
) -> dict[str, list[dict[str, Any]]]:
    prepared: dict[str, list[dict[str, Any]]] = {}
    for task_id, task in tasks_by_id.items():
        seen: set[str] = set()
        payloads: list[dict[str, Any]] = []
        for raw_payload in candidates_by_task.get(task_id, []) or []:
            payload = _validated_preview_payload(task, raw_payload)
            if payload is None:
                continue
            marker = _answer_key(payload)
            if marker in seen:
                continue
            seen.add(marker)
            payloads.append(payload)
        prepared[task_id] = payloads
    return prepared


def run_preview_oracle(
    session: requests.Session,
    auth: UchebnikSession,
    spec_id: Any,
    tasks_by_id: dict[str, dict[str, Any]],
    *,
    preview_mode: str = PREVIEW_MODE,
    candidates_by_task: dict[str, list[dict[str, Any]]] | None = None,
    extra_candidates: dict[str, Any] | None = None,
    budget: PreviewOracleBudget | None = None,
    max_rounds: int = PREVIEW_ORACLE_MAX_ROUNDS,
    max_requests: int = PREVIEW_ORACLE_MAX_REQUESTS,
    retry_delay: float = 0.7,
) -> tuple[dict[str, dict[str, Any]], bool, str]:
    """Проверить кандидатов в отдельных preview-попытках.

    Возвращает подтверждённые сервером ответы, совпал ли набор заданий
    спецификации и краткую диагностику без самих ответов.
    """
    if preview_mode not in PREVIEW_MODES:
        raise CdzError(f"Неизвестный preview-режим: {preview_mode}")
    if max_rounds < 1:
        raise CdzError("Максимум раундов preview-oracle должен быть >= 1.")
    if max_requests < 1:
        raise CdzError("Максимум запросов preview-oracle должен быть >= 1.")
    if budget is None:
        budget = PreviewOracleBudget(
            max_rounds=max_rounds, max_requests=max_requests
        )
    elif budget.max_rounds < 1 or budget.max_requests < 1:
        raise CdzError("Лимиты preview-oracle должны быть >= 1.")

    if candidates_by_task is None:
        candidates_by_task = build_preview_candidates(
            tasks_by_id, extra_candidates
        )
    prepared = _coerce_oracle_candidates(tasks_by_id, candidates_by_task)

    real_ids = set(tasks_by_id)
    task_order = list(tasks_by_id)
    initial_counts = {
        task_id: len(prepared.get(task_id) or [])
        for task_id in task_order
    }
    pending = {
        task_id: list(prepared.get(task_id) or [])
        for task_id in task_order
    }
    if not any(pending.values()):
        missing_desc = ", ".join(
            f"{task_id} ({answer_type(tasks_by_id[task_id]) or '?'})"
            for task_id in task_order
            if initial_counts[task_id] == 0
        )
        return {}, False, (
            f"нет кандидатов для проверки: {missing_desc}; "
            "автоподбор поддерживает answer/single и небольшой "
            "answer/multiple"
        )

    confirmed: dict[str, dict[str, Any]] = {}
    matched = False
    rejected_total = 0
    stop_reason = ""

    while True:
        active = [
            task_id
            for task_id in task_order
            if task_id not in confirmed and pending.get(task_id)
        ]
        if not active:
            break
        if budget.rounds >= budget.max_rounds:
            stop_reason = "лимит раундов preview-oracle"
            break
        if budget.remaining_requests < 5:
            stop_reason = "лимит запросов preview-oracle"
            break

        allowed = min(len(active), budget.remaining_requests - 4)
        if allowed <= 0:
            stop_reason = "лимит запросов preview-oracle"
            break
        round_tasks = active[:allowed]
        if not budget.take_round():
            stop_reason = "лимит раундов preview-oracle"
            break
        if not budget.take_request():
            stop_reason = "лимит запросов preview-oracle"
            break

        print(
            f"\n→ Preview-oracle раунд {budget.rounds}/"
            f"{budget.max_rounds}: проверяю заданий "
            f"{len(round_tasks)} из {len(active)}."
        )
        try:
            target = create_preview_target(
                session,
                auth,
                spec_id,
                preview_mode=preview_mode,
            )
        except (CdzError, requests.RequestException) as exc:
            stop_reason = f"ошибка создания preview: {exc}"
            break
        if not target:
            stop_reason = "не удалось создать preview"
            break
        preview_id, preview_player = target

        if not budget.take_request():
            stop_reason = "лимит запросов preview-oracle"
            break
        try:
            preview_attempt = start_preview_attempt(
                session, auth, preview_id, preview_player
            )
        except (CdzError, requests.RequestException) as exc:
            stop_reason = f"ошибка запуска preview: {exc}"
            break

        preview_tasks = all_tasks(preview_attempt)
        preview_ids = {
            str(task.get("id")) for _group, task in preview_tasks
        }
        attempt_id = (
            preview_attempt.get("challenge_attempt_id")
            or preview_attempt.get("id")
        )
        if not attempt_id:
            stop_reason = "preview-попытка не содержит id"
            break

        if preview_ids != real_ids:
            if budget.take_request():
                try:
                    complete_attempt(session, auth, preview_id)
                except (CdzError, requests.RequestException):
                    pass
            missing = len(real_ids - preview_ids)
            extra = len(preview_ids - real_ids)
            return {}, False, (
                "набор заданий не совпал: "
                f"нет {missing}, лишних {extra}"
            )

        matched = True
        submitted: dict[str, dict[str, Any]] = {}
        immediate_verdicts: dict[str, str] = {}
        for task_id in round_tasks:
            if budget.remaining_requests <= 2:
                stop_reason = "лимит запросов preview-oracle"
                break
            task = tasks_by_id[task_id]
            if not pending.get(task_id):
                continue
            candidate = _validated_preview_payload(
                task, pending[task_id][0]
            )
            if candidate is None:
                pending[task_id].pop(0)
                rejected_total += 1
                continue
            if not budget.take_request():
                stop_reason = "лимит запросов preview-oracle"
                break
            ok, feedback = submit_answer_with_feedback(
                session,
                auth,
                task.get("id", task_id),
                attempt_id,
                candidate,
                quiet=True,
            )
            if not ok:
                print(
                    "⚠ Preview-oracle: не удалось отправить кандидата "
                    f"для задания {task_id}."
                )
                continue
            submitted[task_id] = candidate
            verdict = _preview_feedback_verdict(feedback)
            immediate_verdicts[task_id] = verdict
            revealed = _preview_feedback_answer(task, feedback)
            if revealed is not None and task_id not in confirmed:
                confirmed[task_id] = revealed
                pending[task_id] = []
            elif verdict == "correct" and task_id not in confirmed:
                confirmed[task_id] = candidate
                pending[task_id] = []

        if not budget.take_request():
            stop_reason = "лимит запросов preview-oracle"
            break
        try:
            completed = complete_attempt(session, auth, preview_id)
        except (CdzError, requests.RequestException) as exc:
            logger.warning(
                "Preview-oracle: ошибка завершения preview-попытки: %s",
                exc,
            )
            completed = None
        if completed is None:
            stop_reason = "не удалось завершить preview-попытку"
            break

        result: dict[str, Any] | None = None
        for result_try in range(3):
            if budget.remaining_requests <= 0 or not budget.take_request():
                stop_reason = "лимит запросов preview-oracle"
                break
            try:
                fetched = fetch_attempt_result(
                    session, auth, preview_id, attempt_id
                )
            except (CdzError, requests.RequestException) as exc:
                logger.warning(
                    "Preview-oracle: ошибка результата preview: %s", exc
                )
                fetched = None
            if fetched is not None:
                result = fetched
                if _iter_result_tasks(fetched):
                    break
            if (
                result_try < 2
                and budget.remaining_requests > 0
                and retry_delay > 0
            ):
                time.sleep(retry_delay)
                if budget.remaining_requests <= 0:
                    stop_reason = "лимит запросов preview-oracle"
                    break
        if (
            (result is None or not _iter_result_tasks(result))
            and budget.remaining_requests > 0
            and budget.take_request()
        ):
            try:
                fallback = fetch_task_answers(
                    session, auth, preview_id, attempt_id
                )
            except (CdzError, requests.RequestException) as exc:
                logger.warning(
                    "Preview-oracle: ошибка task/answers: %s", exc
                )
                fallback = None
            if fallback is not None:
                result = fallback

        if result is None:
            if not stop_reason:
                stop_reason = "результат preview недоступен"
            break

        before_confirmed = len(confirmed)
        before_rejected = rejected_total

        revealed_answers = extract_preview_answers(
            result, tasks_by_id, verbose=False
        )
        for task_id, payload in revealed_answers.items():
            if task_id in confirmed or task_id not in tasks_by_id:
                continue
            valid = _validated_preview_payload(
                tasks_by_id[task_id], payload
            )
            if valid is not None:
                confirmed[task_id] = valid
                pending[task_id] = []

        for task_id, payload in extract_correct_answers(result).items():
            if task_id in confirmed or task_id not in tasks_by_id:
                continue
            valid = _validated_preview_payload(
                tasks_by_id[task_id], payload
            )
            if valid is not None:
                confirmed[task_id] = valid
                pending[task_id] = []

        result_tasks: dict[str, dict[str, Any]] = {}
        for task in _iter_result_tasks(result):
            task_id = _task_result_id(task)
            if task_id:
                result_tasks[task_id] = task

        for task_id, candidate in submitted.items():
            if task_id in confirmed:
                continue
            result_task = result_tasks.get(task_id)
            verdict = _preview_task_verdict(result_task)
            if verdict == "unknown":
                verdict = immediate_verdicts.get(task_id, "unknown")
            if verdict == "correct":
                confirmed[task_id] = candidate
                pending[task_id] = []
            elif verdict == "wrong":
                if pending.get(task_id):
                    pending[task_id].pop(0)
                    rejected_total += 1

        last_round_confirmed = len(confirmed) - before_confirmed
        last_round_rejected = rejected_total - before_rejected
        print(
            "   Подтверждено всего: "
            f"{len(confirmed)}/{len(task_order)}; "
            f"в раунде +{last_round_confirmed} ответов, "
            f"отклонено кандидатов {last_round_rejected}."
        )
        if (
            len(confirmed) == before_confirmed
            and rejected_total == before_rejected
        ):
            stop_reason = "сервер не дал вердикта по проверенным ответам"
            break

    exhausted = [
        task_id
        for task_id in task_order
        if task_id not in confirmed
        and initial_counts[task_id] > 0
        and not pending.get(task_id)
    ]
    missing = [
        task_id for task_id in task_order if initial_counts[task_id] == 0
    ]
    parts = [
        f"раундов {budget.rounds}",
        f"запросов {budget.requests}",
        f"подтверждено {len(confirmed)} из {len(task_order)}",
    ]
    if rejected_total:
        parts.append(f"отклонено кандидатов {rejected_total}")
    if exhausted:
        parts.append(
            "кандидаты закончились: " + ", ".join(exhausted)
        )
    if missing:
        parts.append("нет кандидатов: " + ", ".join(missing))
    if stop_reason:
        parts.append(stop_reason)
    diagnostics = "; ".join(parts)
    logger.info(
        "Preview-oracle spec_id=%s: %s", spec_id, diagnostics
    )
    return confirmed, matched, diagnostics


def fetch_platform_answers(
    session: requests.Session,
    auth: UchebnikSession,
    challenge_id: str,
    tasks: list[tuple[dict[str, Any], dict[str, Any]]],
    *,
    title: str = "",
    fallback_title: str = "",
    subject_ids: Iterable[Any] | None = None,
    max_specs: int = 5,
    preview_mode: str = PREVIEW_MODE,
    preview_oracle: bool = False,
    preview_candidates: dict[str, Any] | None = None,
    preview_oracle_rounds: int = PREVIEW_ORACLE_MAX_ROUNDS,
    preview_oracle_max_requests: int = PREVIEW_ORACLE_MAX_REQUESTS,
) -> dict[str, dict[str, Any]]:
    """Найти ответы через preview-режим спецификации из библиотеки.

    Возвращает пустой словарь, если спецификация не найдена, не совпала
    по набору заданий или сервер скрыл правильные ответы (диагностика
    печатается в stdout). С preview_oracle дополнительно проверяет
    кандидатов в отдельных preview-попытках и принимает только ответы,
    подтверждённые сервером.
    """
    if preview_mode not in PREVIEW_MODES:
        raise CdzError(f"Неизвестный preview-режим: {preview_mode}")
    if preview_oracle:
        if preview_oracle_rounds < 1:
            raise CdzError(
                "Максимум раундов preview-oracle должен быть >= 1."
            )
        if preview_oracle_max_requests < 1:
            raise CdzError(
                "Максимум запросов preview-oracle должен быть >= 1."
            )

    tasks_by_id = {
        str(task.get("id")): task for _group, task in tasks
    }
    if not tasks_by_id:
        return {}

    use_oracle = bool(preview_oracle)
    oracle_candidates: dict[str, list[dict[str, Any]]] = {}
    oracle_budget: PreviewOracleBudget | None = None
    if use_oracle:
        oracle_candidates = build_preview_candidates(
            tasks_by_id, preview_candidates
        )
        unsupported = [
            f"{task_id} ({answer_type(task) or '?'})"
            for task_id, task in tasks_by_id.items()
            if not oracle_candidates.get(task_id)
        ]
        if unsupported:
            print(
                "⚠ Preview-oracle: нет кандидатов для заданий: "
                + ", ".join(unsupported)
                + ". Автоподбор поддерживает answer/single и небольшой "
                "answer/multiple; для остальных типов передай "
                "--preview-candidates."
            )
        if not any(oracle_candidates.values()):
            print(
                "⚠ Preview-oracle: кандидатов нет — проверяю только "
                "обычный preview без подбора."
            )
            use_oracle = False
        else:
            oracle_budget = PreviewOracleBudget(
                max_rounds=preview_oracle_rounds,
                max_requests=preview_oracle_max_requests,
            )

    subjects = {str(value) for value in (subject_ids or [])}
    resolved_title = str(title or "").strip()
    if not resolved_title and challenge_id:
        info = get_challenge_info(session, auth, challenge_id) or {}
        resolved_title = str(info.get("title") or "").strip()
        if not subjects:
            subjects = {
                str(value) for value in (info.get("subject_ids") or [])
            }
    if not resolved_title:
        print("⚠ Не знаю название ЦДЗ — поиск в библиотеке пропущен.")
        return {}

    titles = [resolved_title]
    if (
        fallback_title
        and normalize_title(fallback_title) != normalize_title(resolved_title)
    ):
        titles.append(fallback_title)

    candidates: list[dict[str, Any]] = []
    for search_title in titles:
        print(f"\nИщу ЦДЗ в библиотеке: {search_title!r}")
        candidates = find_test_specifications(
            session,
            auth,
            search_title,
            subject_ids=subjects,
        )
        if not candidates and subjects:
            print(
                "⚠ С подходящим предметом спецификаций нет — "
                "пробую искать только по названию."
            )
            candidates = find_test_specifications(
                session, auth, search_title
            )
        if candidates:
            resolved_title = search_title
            break

    if not candidates:
        print("⚠ Точного совпадения названия в библиотеке не найдено.")
        return {}

    print(f"Найдено спецификаций: {len(candidates)}.")
    real_ids = set(tasks_by_id)
    matched_spec_id = ""
    matched_diagnostics = ""
    for candidate in candidates[:max_specs]:
        spec_id = str(candidate.get("id") or "")
        if not spec_id:
            continue
        name = candidate.get("name") or candidate.get("title") or ""
        print(f"\n→ Проверяю спецификацию {spec_id}: {name}")

        if use_oracle:
            answers, oracle_matched, oracle_diagnostics = (
                run_preview_oracle(
                    session,
                    auth,
                    spec_id,
                    tasks_by_id,
                    preview_mode=preview_mode,
                    candidates_by_task=oracle_candidates,
                    budget=oracle_budget,
                )
            )
            if oracle_matched:
                if not matched_spec_id:
                    matched_spec_id = spec_id
                if not matched_diagnostics:
                    matched_diagnostics = oracle_diagnostics
            if answers:
                print(
                    f"✓ Preview-oracle спецификации {spec_id}: "
                    f"подтверждено ответов {len(answers)} из {len(real_ids)}."
                )
                return answers
            if oracle_matched:
                print(
                    f"⚠ Preview-oracle спецификации {spec_id} не подтвердил "
                    f"ответы ({oracle_diagnostics}) — пропускаю."
                )
                break
            print(
                f"⚠ Preview-oracle спецификации {spec_id}: "
                f"{oracle_diagnostics} — пропускаю."
            )
            if (
                oracle_budget is not None
                and (
                    oracle_budget.rounds >= oracle_budget.max_rounds
                    or oracle_budget.remaining_requests < 5
                )
            ):
                print(
                    "⚠ Лимит preview-oracle исчерпан — остальные "
                    "спецификации не проверяю."
                )
                break
            continue

        target = create_preview_target(
            session, auth, spec_id, preview_mode=preview_mode
        )
        if not target:
            continue
        preview_id, preview_player = target

        try:
            preview_attempt = start_preview_attempt(
                session, auth, preview_id, preview_player
            )
        except CdzError as exc:
            print(f"⚠ Не удалось запустить preview: {exc}")
            continue

        preview_tasks = all_tasks(preview_attempt)
        preview_ids = {
            str(task.get("id")) for _group, task in preview_tasks
        }
        preview_attempt_id = (
            preview_attempt.get("challenge_attempt_id")
            or preview_attempt.get("id")
        )
        logger.info(
            "Preview запущен: spec_id=%s, preview_id=%s, attempt_id=%s, "
            "заданий=%s, use_case=%s",
            spec_id,
            preview_id,
            preview_attempt_id,
            len(preview_ids),
            preview_attempt.get("use_case"),
        )
        if complete_attempt(session, auth, preview_id) is None:
            print("⚠ Preview-попытку не удалось завершить — пропускаю.")
            continue

        if preview_ids != real_ids:
            missing = len(real_ids - preview_ids)
            extra = len(preview_ids - real_ids)
            print(
                "⚠ Набор заданий не совпал: "
                f"нет {missing}, лишних {extra} — пропускаю."
            )
            continue

        if not matched_spec_id:
            matched_spec_id = spec_id
        answers, _result, diagnostics = (
            fetch_preview_answers_with_retry(
                session,
                auth,
                preview_id,
                preview_attempt_id,
                tasks_by_id,
            )
        )
        if not answers:
            if not matched_diagnostics:
                matched_diagnostics = diagnostics
            print(
                "⚠ Preview не отдал правильные ответы "
                f"({diagnostics}) — пропускаю."
            )
            continue

        print(
            f"✓ Спецификация {spec_id} совпала: "
            f"ответов {len(answers)} из {len(real_ids)}."
        )
        return answers

    if matched_spec_id:
        detail = matched_diagnostics or "ответов нет"
        if use_oracle:
            print(
                f"⚠ Спецификация {matched_spec_id} совпала по набору "
                "заданий, но preview-oracle не подтвердил правильные "
                f"ответы ({detail})."
            )
        else:
            print(
                f"⚠ Спецификация {matched_spec_id} совпала по набору "
                "заданий, но сервер не отдал правильные ответы "
                f"({detail}) — ответы из библиотеки получить не удалось."
            )
    else:
        print(
            "⚠ Подходящая спецификация с теми же заданиями не найдена."
        )
    return {}


def _is_task_correct(task: dict[str, Any]) -> bool:
    feedback = task.get("answer_feedback")
    if not isinstance(feedback, dict):
        feedback = {}
    score = task.get("score") or 0
    max_score = task.get("max_score") or 0
    if feedback.get("correctness") == "CORRECT":
        return True
    if not feedback.get("correctness") and max_score and score >= max_score:
        return True
    return False


def extract_correct_answers(
    result: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """Вернуть ответы только по заданиям, которые были зачтены верно."""
    answers: dict[str, dict[str, Any]] = {}
    for task in _iter_result_tasks(result):
        task_id = _task_result_id(task)
        user_answer = task.get("user_answer")
        if not task_id or not isinstance(user_answer, dict):
            continue

        if not _is_task_correct(task):
            continue

        answer = task.get("answer")
        payload = dict(user_answer)
        payload.setdefault(
            "@answer_type",
            answer.get("type") if isinstance(answer, dict) else None,
        )
        if not payload.get("@answer_type"):
            continue
        answers[task_id] = payload
    return answers


def extract_attempt_answers(
    attempt: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """Вернуть ответы, уже сохранённые в открытой попытке на сервере."""
    answers: dict[str, dict[str, Any]] = {}
    for _group, task in all_tasks(attempt):
        task_id = task.get("id")
        user_answer = task.get("user_answer")
        if not task_id or not isinstance(user_answer, dict) or not user_answer:
            continue
        payload = dict(user_answer)
        payload.setdefault("@answer_type", answer_type(task))
        if not payload.get("@answer_type"):
            continue
        answers[str(task_id)] = payload
    return answers


def extract_wrong_answers(
    result: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """Вернуть ответы, которые сервер проверил и признал неверными."""
    wrong: dict[str, dict[str, Any]] = {}
    for group in result.get("results") or []:
        for task in group.get("challenge_tasks") or []:
            task_id = task.get("id")
            user_answer = task.get("user_answer")
            if not task_id or not isinstance(user_answer, dict) or not user_answer:
                continue
            if _is_task_correct(task):
                continue

            payload = dict(user_answer)
            payload.setdefault(
                "@answer_type",
                (task.get("answer") or {}).get("type"),
            )
            if not payload.get("@answer_type"):
                continue
            feedback = task.get("answer_feedback") or {}
            wrong[str(task_id)] = {
                "answer": payload,
                "score": task.get("score"),
                "max_score": task.get("max_score"),
                "feedback": feedback.get("correctness"),
            }
    return wrong


def select_source_attempt(
    attempts: list[dict[str, Any]],
    source_attempt_id: int | None = None,
) -> dict[str, Any] | None:
    completed = [a for a in attempts if a.get("complete_attempt")]
    if source_attempt_id is not None:
        for attempt in completed:
            if str(attempt.get("attempt_id")) == str(source_attempt_id):
                return attempt
        return None
    if not completed:
        return None

    def score_key(attempt: dict[str, Any]) -> tuple[float, int, str]:
        got = int(attempt.get("got_score") or 0)
        maximum = int(attempt.get("max_score") or 0)
        ratio = got / maximum if maximum else 0.0
        return (ratio, got, str(attempt.get("complete_attempt") or ""))

    return max(completed, key=score_key)


def load_answer_bank(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CdzError(f"Не удалось прочитать банк ответов {path}: {exc}") from exc

    if isinstance(raw, dict) and isinstance(raw.get("answers"), dict):
        raw = raw["answers"]
    if not isinstance(raw, dict):
        raise CdzError(f"Банк ответов {path} должен быть JSON-объектом.")

    bank: dict[str, dict[str, Any]] = {}
    for task_id, value in raw.items():
        if isinstance(value, dict) and isinstance(value.get("answer"), dict):
            value = value["answer"]
        if isinstance(value, dict):
            bank[str(task_id)] = value
    return bank


def save_answer_bank(
    path: Path, answers: dict[str, dict[str, Any]]
) -> None:
    payload = {
        "_meta": {
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        },
        "answers": answers,
    }
    _atomic_write_text(
        path,
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
    )


def _answer_key(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def load_wrong_answers(
    path: Path,
) -> dict[str, list[dict[str, Any]]]:
    """Загрузить историю неверных ответов по task_id."""
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CdzError(
            f"Не удалось прочитать историю ошибок {path}: {exc}"
        ) from exc

    if isinstance(raw, dict) and isinstance(raw.get("wrong"), dict):
        raw = raw["wrong"]
    if not isinstance(raw, dict):
        return {}

    wrong: dict[str, list[dict[str, Any]]] = {}
    for task_id, value in raw.items():
        records = value if isinstance(value, list) else [value]
        cleaned: list[dict[str, Any]] = []
        for record in records:
            if not isinstance(record, dict):
                continue
            answer = record.get("answer")
            if not isinstance(answer, dict):
                answer = record
            if not answer:
                continue
            cleaned.append({"answer": answer})
        if cleaned:
            wrong[str(task_id)] = cleaned
    return wrong


def save_wrong_answers(
    path: Path, wrong: dict[str, list[dict[str, Any]]]
) -> None:
    payload = {
        "_meta": {
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        },
        "wrong": wrong,
    }
    _atomic_write_text(
        path,
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
    )


def merge_wrong_answer(
    wrong: dict[str, list[dict[str, Any]]],
    task_id: str,
    record: dict[str, Any],
    *,
    limit: int = 5,
) -> None:
    """Добавить неверный ответ, убрав дубликаты и старые записи."""
    answer = record.get("answer")
    if not isinstance(answer, dict) or not answer:
        return
    key = _answer_key(answer)
    records = wrong.setdefault(str(task_id), [])
    records[:] = [
        existing
        for existing in records
        if _answer_key(existing.get("answer") or {}) != key
    ]
    records.append(
        {
            "answer": answer,
            "score": record.get("score"),
            "max_score": record.get("max_score"),
            "feedback": record.get("feedback"),
        }
    )
    del records[:-limit]


def forget_wrong_answer(
    wrong: dict[str, list[dict[str, Any]]],
    task_id: str,
    correct_payload: dict[str, Any],
) -> None:
    """Убрать запись, если этот же ответ сервер теперь подтвердил."""
    key = _answer_key(correct_payload)
    records = wrong.get(str(task_id))
    if not records:
        return
    records[:] = [
        record
        for record in records
        if _answer_key(record.get("answer") or {}) != key
    ]
    if not records:
        wrong.pop(str(task_id), None)


def print_result_summary(result: dict[str, Any] | None) -> None:
    if not result:
        return
    info = result.get("attempt_info") or {}
    if not info:
        return
    got = info.get("got_score")
    maximum = info.get("max_score")
    correct = info.get("amount_correct_answer")
    wrong = info.get("amount_wrong_answer")
    missed = info.get("amount_missed_answer")
    print(
        f"Результат: {got}/{maximum} баллов; "
        f"верно {correct}, ошибок {wrong}, пропущено {missed}."
    )


# ---------------------------------------------------------------------------
# Сохранение попыток
# ---------------------------------------------------------------------------


def safe_filename(value: str, limit: int = 40) -> str:
    cleaned = re.sub(r"[^a-zA-Zа-яА-Я0-9._-]+", "_", value, flags=re.UNICODE)
    return cleaned.strip("_")[:limit] or "cdz"


def attempt_save_path(
    item: CdzItem,
    challenge_id: str,
    attempt: dict[str, Any],
) -> Path:
    directory = ROOT / "attempts"
    attempt_id = attempt.get("challenge_attempt_id") or attempt.get("id")
    filename = (
        f"attempt_{item.event_date}_{safe_filename(item.subject)}_"
        f"{challenge_id}_{attempt_id}.json"
    )
    return directory / filename


def save_attempt(
    item: CdzItem,
    challenge_id: str,
    attempt: dict[str, Any],
    answers: dict[str, Any] | None = None,
) -> Path:
    path = attempt_save_path(item, challenge_id, attempt)
    path.parent.mkdir(exist_ok=True)
    payload = {
        "_meta": {
            "saved_at": datetime.now().isoformat(timespec="seconds"),
            "subject": item.subject,
            "title": item.title,
            "event_date": item.event_date,
            "homework_entry_id": item.homework_entry_id,
            "material_uuid": item.material_uuid,
            "challenge_id": challenge_id,
            "answers": answers or {},
        },
        "attempt": attempt,
    }
    _atomic_write_text(
        path,
        json.dumps(payload, ensure_ascii=False, indent=2),
    )
    return path


def load_saved_attempt_answers(
    path: Path,
    attempt_id: Any,
    challenge_id: str,
) -> dict[str, Any]:
    """Достать локально сохранённые ответы, если файл от той же попытки."""
    if not path.exists():
        return {}
    try:
        meta, saved = load_attempt_file(path)
    except CdzError:
        return {}
    saved_id = saved.get("challenge_attempt_id") or saved.get("id")
    if str(saved_id) != str(attempt_id):
        return {}
    saved_challenge = str(meta.get("challenge_id") or "")
    if saved_challenge and saved_challenge != str(challenge_id):
        return {}
    answers = meta.get("answers") or {}
    if not isinstance(answers, dict):
        return {}
    return {
        str(key): dict(value)
        for key, value in answers.items()
        if isinstance(value, dict)
    }


def save_attempt_with_recovered_answers(
    item: CdzItem,
    challenge_id: str,
    attempt: dict[str, Any],
    recovered_answers: dict[str, Any] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Сохранить попытку, объединив локальные и серверные ответы."""
    path = attempt_save_path(item, challenge_id, attempt)
    attempt_id = attempt.get("challenge_attempt_id") or attempt.get("id")
    answers = load_saved_attempt_answers(path, attempt_id, challenge_id)
    answers.update(recovered_answers or {})
    path = save_attempt(item, challenge_id, attempt, answers=answers)
    return path, answers


def format_answers_count(count: int) -> str:
    value = abs(int(count))
    n100 = value % 100
    n10 = value % 10
    if 11 <= n100 <= 19:
        word = "ответов"
    elif n10 == 1:
        word = "ответ"
    elif 2 <= n10 <= 4:
        word = "ответа"
    else:
        word = "ответов"
    return f"{count} {word}"


def confirm_continue_open_attempt(
    attempt_id: Any,
    answered_count: int,
    total_tasks: int,
    started_at: str = "",
) -> bool:
    """Спросить, продолжать ли найденную незавершённую попытку."""
    when = f" (начата {started_at})" if started_at else ""
    print(
        f"\nНайдена незавершённая попытка #{attempt_id}{when}: "
        f"введено {format_answers_count(answered_count)} "
        f"из {total_tasks}."
    )
    while True:
        try:
            raw = input(
                "Продолжить запущенную попытку "
                f"(введено {format_answers_count(answered_count)})? "
                "[Y/n]: "
            ).strip().lower()
        except EOFError:
            print()
            return False
        if not raw or raw in ("y", "yes", "д", "да"):
            return True
        if raw in ("n", "no", "н", "нет"):
            return False
        print("Введи «y» (продолжить) или «n» (выйти).")


def print_challenge_attempt_info(info: dict[str, Any]) -> None:
    open_id = info.get("last_attempt_id")
    if open_id:
        open_text = f"незавершённая попытка: {open_id}"
        started_at = info.get("last_attempt_started_at")
        if started_at:
            open_text += f" (начата {started_at})"
    else:
        open_text = "незавершённой попытки нет"
    print(
        f"Заданий: {info.get('task_total_count', '?')}; "
        f"попыток уже: {info.get('number_of_attempt', '?')}; "
        f"{open_text}"
    )


def resume_open_attempt_if_present(
    session: requests.Session,
    auth: UchebnikSession,
    challenge_id: str,
    player: dict[str, Any],
    info: dict[str, Any] | None,
) -> tuple[str, dict[str, Any] | None, dict[str, Any]]:
    """Подключиться к незавершённой попытке, если сервер её показывает.

    Повторный ``start-attempt`` при наличии открытой попытки не создаёт
    новую, а возвращает ту же попытку с уже введёнными ответами.
    """
    open_id = (info or {}).get("last_attempt_id")
    if not open_id:
        return "none", None, {}
    attempt = start_attempt(session, auth, challenge_id, player)
    attempt_id = attempt.get("challenge_attempt_id") or attempt.get("id")
    if str(attempt_id) != str(open_id):
        print(
            "⚠ Незавершённая попытка уже закрыта — создана новая "
            f"попытка #{attempt_id}."
        )
        return "new", attempt, {}
    answers = extract_attempt_answers(attempt)
    total = len(all_tasks(attempt))
    started_at = str(
        attempt.get("challenge_attempt_started_at")
        or (info or {}).get("last_attempt_started_at")
        or ""
    )
    if not confirm_continue_open_attempt(
        attempt_id, len(answers), total, started_at
    ):
        return "cancelled", attempt, answers
    print(
        f"Продолжаю запущенную попытку #{attempt_id}: "
        f"введено {format_answers_count(len(answers))} из {total}."
    )
    return "resumed", attempt, answers


def resolve_attempt_path(path: str | Path) -> Path:
    file_path = Path(path)
    if not file_path.is_absolute() and not file_path.exists():
        file_path = ROOT / file_path
    return file_path


def load_attempt_file(path: str | Path) -> tuple[dict[str, Any], dict[str, Any]]:
    file_path = resolve_attempt_path(path)
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CdzError(f"Не удалось прочитать {file_path}: {exc}") from exc

    if isinstance(data, dict) and "attempt" in data:
        return data.get("_meta") or {}, data["attempt"]
    if isinstance(data, dict) and "challenge_test_groups" in data:
        return {}, data
    raise CdzError(f"В файле {file_path} нет данных попытки ЦДЗ.")


def update_saved_answers(
    path: Path | None, task_id: Any, payload: dict[str, Any]
) -> None:
    if not path or not path.exists():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        meta = data.setdefault("_meta", {})
        answers = meta.setdefault("answers", {})
        answers[str(task_id)] = payload
        _atomic_write_text(
            path,
            json.dumps(data, ensure_ascii=False, indent=2),
        )
    except (OSError, ValueError):
        pass


# ---------------------------------------------------------------------------
# Вывод заданий
# ---------------------------------------------------------------------------


def extract_content(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        parts = [extract_content(item) for item in value]
        return "\n".join(part for part in parts if part)
    if isinstance(value, dict):
        for key in (
            "text",
            "content",
            "value",
            "description",
            "relative_url",
            "preview_url",
            "url",
        ):
            if key in value:
                result = extract_content(value[key])
                if result:
                    return result
    return ""


def format_question_element(element: dict[str, Any]) -> str:
    element_type = str(element.get("type") or "")
    text = str(element.get("text") or "").strip()

    if element_type == "content/atomic":
        parts = []
        description = str(
            element.get("description") or element.get("text") or ""
        ).strip()
        if description:
            parts.append(description)
        url = (
            element.get("relative_url")
            or element.get("preview_url")
            or element.get("url")
        )
        if url:
            parts.append(f"[файл: {url}]")
        return "\n".join(parts)

    if element_type.startswith("content/") and element_type != "content/text":
        content = extract_content(element.get("content"))
        if content:
            return content
        if text:
            return text
        # У некоторых типов (audio/video/file) ссылка лежит в самом элементе.
        for key in ("description", "relative_url", "preview_url", "url"):
            value = element.get(key)
            if value:
                return str(value)
        return ""

    if text:
        return text
    return extract_content(element.get("content"))


def format_question(task: dict[str, Any]) -> str:
    parts = []
    for element in task.get("question_elements") or []:
        rendered = format_question_element(element)
        if rendered:
            parts.append(rendered)
    if not parts:
        return "(текст задания не найден — смотри JSON задания)"
    return "\n\n".join(parts)


def option_content(option: dict[str, Any]) -> str:
    return extract_content(option.get("content"))


def format_option(option: dict[str, Any], number: int) -> str:
    text = str(option.get("text") or "").strip()
    content = option_content(option)
    if content and content != text:
        text = (text + " " + content).strip()
    if not text:
        text = "(без текста — см. content)"
    return f"  {number}. {text}"


def answer_type(task: dict[str, Any]) -> str:
    return str((task.get("answer") or {}).get("type") or "")


def all_tasks(attempt: dict[str, Any]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    tasks: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for group in attempt.get("challenge_test_groups") or []:
        for task in group.get("challenge_tasks") or []:
            tasks.append((group, task))
    tasks.sort(
        key=lambda pair: (
            pair[1].get("task_order")
            if pair[1].get("task_order") is not None
            else 0
        )
    )
    return tasks


def format_task_numbers(numbers: set[int]) -> str:
    """Компактно показать номера заданий: 1-3, 5, 8-10."""
    if not numbers:
        return "—"
    parts: list[str] = []
    ordered = sorted(numbers)
    start = prev = ordered[0]
    for number in ordered[1:]:
        if number == prev + 1:
            prev = number
            continue
        parts.append(str(start) if start == prev else f"{start}-{prev}")
        start = prev = number
    parts.append(str(start) if start == prev else f"{start}-{prev}")
    return ", ".join(parts)


def parse_task_numbers(
    spec: str | None, total: int | None = None
) -> set[int] | None:
    """Разобрать диапазон заданий: 1-5, 3, 2-4,7,9-10.

    Номера считаются с единицы. Пустой spec означает все задания.
    """
    if spec is None or not str(spec).strip():
        return None

    numbers: set[int] = set()
    for chunk in re.split(r"[,;\s]+", str(spec).strip()):
        if not chunk:
            continue
        match = re.fullmatch(r"(\d+)\s*[-:–—]\s*(\d+)", chunk)
        if match:
            start, end = int(match.group(1)), int(match.group(2))
            if start > end:
                start, end = end, start
            if start < 1:
                raise CdzError(
                    "Номера заданий начинаются с 1, а не с 0."
                )
            numbers.update(range(start, end + 1))
            continue
        if chunk.isdigit():
            number = int(chunk)
            if number < 1:
                raise CdzError(
                    "Номера заданий начинаются с 1, а не с 0."
                )
            numbers.add(number)
            continue
        raise CdzError(
            f"Неверный диапазон заданий: {chunk!r}. "
            "Примеры: 1-5, 3, 2-4,7,9-10."
        )

    if not numbers:
        raise CdzError("Диапазон заданий пуст.")
    ensure_task_numbers(numbers, total)
    return numbers


def ensure_task_numbers(
    numbers: set[int] | None, total: int | None
) -> None:
    if numbers is None or total is None:
        return
    extra = {number for number in numbers if number > total}
    if extra:
        raise CdzError(
            f"В ЦДЗ всего {total} заданий, а указаны номера "
            f"{format_task_numbers(extra)}."
        )


def print_task(
    task: dict[str, Any],
    number: int,
    total: int,
    *,
    with_options: bool = True,
) -> None:
    task_type = answer_type(task)
    label = TYPE_LABELS.get(task_type, task_type or "неизвестный тип")
    print("\n" + "=" * 80)
    print(f"Задание {number}/{total}  (id {task.get('id')}, тип: {label})")
    print("-" * 80)
    print(format_question(task))

    if with_options:
        options = (task.get("answer") or {}).get("options") or []
        if options:
            if task_type == "answer/match":
                sources = [
                    option
                    for option in options
                    if "match/source" in str(option.get("type") or "")
                ]
                targets = [
                    option
                    for option in options
                    if "match/target" in str(option.get("type") or "")
                ]
                if sources and targets:
                    print("\nИсточники (слева):")
                    for index, option in enumerate(sources, start=1):
                        print(format_option(option, index))
                    print("\nЦели (справа):")
                    for index, option in enumerate(targets, start=1):
                        print(format_option(option, index))
                else:
                    print("\nВарианты:")
                    for index, option in enumerate(options, start=1):
                        print(format_option(option, index))
            elif task_type == "answer/groups":
                groups = [
                    option
                    for option in options
                    if "group" in str(option.get("type") or "")
                ]
                group_ids = {str(group.get("id")) for group in groups}
                items = [
                    option
                    for option in options
                    if str(option.get("id")) not in group_ids
                ]
                if groups and items:
                    print("\nГруппы:")
                    for index, group in enumerate(groups, start=1):
                        print(format_option(group, index))
                    print("\nЭлементы:")
                    for index, item in enumerate(items, start=1):
                        print(format_option(item, index))
                else:
                    print("\nВарианты:")
                    for index, option in enumerate(options, start=1):
                        print(format_option(option, index))
            else:
                print("\nВарианты:")
                for index, option in enumerate(options, start=1):
                    print(format_option(option, index))

    if with_options and task_type not in TYPE_LABELS:
        print("\nСтруктура answer для ручного JSON:")
        print(
            json.dumps(
                task.get("answer") or {},
                ensure_ascii=False,
                indent=2,
            )[:4000]
        )


# ---------------------------------------------------------------------------
# Разбор ручного ответа
# ---------------------------------------------------------------------------


def normalize_option_token(token: str, options: list[dict[str, Any]]) -> dict[str, Any] | None:
    token = token.strip()
    if not token:
        return None

    if token.isdigit():
        number = int(token)
        if 1 <= number <= len(options):
            return options[number - 1]

    for option in options:
        if str(option.get("id")) == token:
            return option

    token_folded = token.casefold()
    for option in options:
        if str(option.get("text") or "").strip().casefold() == token_folded:
            return option

    candidates = [
        option
        for option in options
        if str(option.get("text") or "").strip().casefold().startswith(token_folded)
    ]
    if len(candidates) == 1:
        return candidates[0]
    return None


def parse_single(task: dict[str, Any], raw: str) -> dict[str, Any] | None:
    options = (task.get("answer") or {}).get("options") or []
    option = normalize_option_token(raw, options)
    if not option:
        print("✗ Не понял вариант. Введи номер из списка или точный текст.")
        return None
    return {"@answer_type": "answer/single", "id": option.get("id")}


def parse_multiple(task: dict[str, Any], raw: str) -> dict[str, Any] | None:
    options = (task.get("answer") or {}).get("options") or []
    tokens = [token for token in re.split(r"[,;\s]+", raw) if token]
    selected: list[dict[str, Any]] = []
    for token in tokens:
        option = normalize_option_token(token, options)
        if not option:
            print(f"✗ Не понял вариант: {token}")
            return None
        if option not in selected:
            selected.append(option)
    if not selected:
        print("✗ Не выбрано ни одного варианта.")
        return None
    return {
        "@answer_type": "answer/multiple",
        "ids": [option.get("id") for option in selected],
    }


def parse_number_value(token: str) -> int | float | str:
    token = token.strip().replace(",", ".")
    token = re.sub(r"\s+", "", token)
    try:
        if re.fullmatch(r"-?\d+", token):
            return int(token)
        return float(token)
    except ValueError:
        return token


def parse_number(task: dict[str, Any], raw: str) -> dict[str, Any] | None:
    tokens = [token.strip() for token in raw.split(";") if token.strip()]
    if not tokens:
        print("✗ Пустой ответ.")
        return None
    values = [parse_number_value(token) for token in tokens]
    if any(isinstance(value, str) for value in values):
        print("✗ Не удалось разобрать число. Пример: 42 или 3,14")
        return None
    return {"@answer_type": "answer/number", "number": values}


def parse_string(task: dict[str, Any], raw: str) -> dict[str, Any]:
    if "|||" in raw:
        values = [part.strip() for part in raw.split("|||")]
    else:
        values = [raw.strip()]
    return {"@answer_type": "answer/string", "string": values}


def parse_string_multiple(task: dict[str, Any], raw: str) -> dict[str, Any]:
    values = [part.strip() for part in raw.split("|||")]
    answers = [
        {
            "id": str(uuid.uuid4()),
            "strings": [value],
            "num": index,
            "group": 0,
        }
        for index, value in enumerate(values)
    ]
    return {"@answer_type": "answer/string/multiple", "answers": answers}


def parse_number_interval(task: dict[str, Any], raw: str) -> dict[str, Any]:
    return {"@answer_type": "answer/number/interval", "number": raw.strip()}


def parse_order(task: dict[str, Any], raw: str) -> dict[str, Any] | None:
    options = (task.get("answer") or {}).get("options") or []
    if not options:
        print("✗ В задании нет вариантов для упорядочивания.")
        return None

    tokens = [token for token in re.split(r"[,;\s]+", raw) if token]
    ordered: list[dict[str, Any]] = []
    for token in tokens:
        option = normalize_option_token(token, options)
        if not option:
            print(f"✗ Не понял вариант: {token}")
            return None
        if option in ordered:
            print(f"✗ Вариант {token} указан несколько раз.")
            return None
        ordered.append(option)

    if len(ordered) != len(options):
        print(
            f"⚠ Указано {len(ordered)} из {len(options)} вариантов. "
            "Лучше перечислить все варианты в нужном порядке."
        )
    if not ordered:
        print("✗ Пустой ответ.")
        return None
    return {
        "@answer_type": "answer/order",
        "ids_order": [option.get("id") for option in ordered],
    }


def typed_options(
    task: dict[str, Any], option_type: str
) -> list[dict[str, Any]]:
    options = (task.get("answer") or {}).get("options") or []
    return [
        option
        for option in options
        if option_type in str(option.get("type") or "")
    ]


def parse_match(task: dict[str, Any], raw: str) -> dict[str, Any] | None:
    sources = typed_options(task, "match/source")
    targets = typed_options(task, "match/target")

    if not sources or not targets:
        print(
            "✗ В задании не найдены source/target-варианты. "
            "Введи JSON ответа вручную."
        )
        return None

    pairs = re.findall(r"(\d+)\s*(?:-|—|–|:|>|→)\s*(\d+)", raw)
    if not pairs:
        numbers = [int(number) for number in re.findall(r"\d+", raw)]
        if len(numbers) % 2 == 0 and numbers:
            pairs = [
                (str(numbers[i]), str(numbers[i + 1]))
                for i in range(0, len(numbers), 2)
            ]
    if not pairs:
        print("✗ Не понял пары. Пример: 1-3, 2-1")
        return None

    matches: dict[str, list[str]] = {}
    for source_number, target_number in pairs:
        source_index = int(source_number) - 1
        target_index = int(target_number) - 1
        if not (0 <= source_index < len(sources)):
            print(f"✗ Нет источника {source_number}")
            return None
        if not (0 <= target_index < len(targets)):
            print(f"✗ Нет цели {target_number}")
            return None
        matches[str(sources[source_index].get("id"))] = [
            str(targets[target_index].get("id"))
        ]

    if not matches:
        print("✗ Пустой ответ.")
        return None

    mapped = len(matches)
    if mapped < len(sources):
        print(
            f"⚠ Сопоставлено {mapped} из {len(sources)} источников. "
            "Можно отправить так, но лучше заполнить все."
        )
    return {"@answer_type": "answer/match", "match": matches}


def parse_groups(task: dict[str, Any], raw: str) -> dict[str, Any] | None:
    groups = typed_options(task, "group")
    all_options = (task.get("answer") or {}).get("options") or []
    group_ids = {str(group.get("id")) for group in groups}
    items = [
        option
        for option in all_options
        if str(option.get("id")) not in group_ids
    ]

    if not groups or not items:
        print(
            "✗ В задании не найдены группы/элементы. "
            "Введи JSON ответа вручную."
        )
        return None

    pairs = re.findall(r"(\d+)\s*(?:-|—|–|:|>|→)\s*(\d+)", raw)
    if not pairs:
        numbers = [int(number) for number in re.findall(r"\d+", raw)]
        if len(numbers) % 2 == 0 and numbers:
            pairs = [
                (str(numbers[i]), str(numbers[i + 1]))
                for i in range(0, len(numbers), 2)
            ]
    if not pairs:
        print("✗ Не понял распределение. Пример: 1-2, 2-1, 3-1")
        return None

    group_items: dict[str, list[str]] = {
        str(group.get("id")): [] for group in groups
    }
    assigned_items: set[str] = set()

    for item_number, group_number in pairs:
        item_index = int(item_number) - 1
        group_index = int(group_number) - 1
        if not (0 <= item_index < len(items)):
            print(f"✗ Нет элемента {item_number}")
            return None
        if not (0 <= group_index < len(groups)):
            print(f"✗ Нет группы {group_number}")
            return None
        item_id = str(items[item_index].get("id"))
        group_id = str(groups[group_index].get("id"))
        if item_id in assigned_items:
            print(f"⚠ Элемент {item_number} указан несколько раз — учтён последний.")
        assigned_items.add(item_id)
        for ids in group_items.values():
            if item_id in ids:
                ids.remove(item_id)
        group_items[group_id].append(item_id)

    if len(assigned_items) < len(items):
        print(
            f"⚠ Распределено {len(assigned_items)} из {len(items)} элементов. "
            "Можно отправить так."
        )

    payload_groups = [
        {
            "group_id": str(group.get("id")),
            "options_ids": group_items[str(group.get("id"))],
        }
        for group in groups
    ]
    return {"@answer_type": "answer/groups", "groups": payload_groups}


def build_answer(task: dict[str, Any], raw: str) -> dict[str, Any] | None:
    raw = raw.strip()
    if not raw:
        return None

    # Любой тип можно отправить вручную полным JSON-ответом.
    if raw.startswith("{"):
        try:
            payload = json.loads(raw)
        except ValueError as exc:
            print(f"✗ Некорректный JSON: {exc}")
            return None
        if not isinstance(payload, dict):
            print("✗ JSON должен быть объектом.")
            return None
        payload.setdefault("@answer_type", answer_type(task))
        return payload

    task_type = answer_type(task)
    if task_type == "answer/single":
        return parse_single(task, raw)
    if task_type == "answer/multiple":
        return parse_multiple(task, raw)
    if task_type == "answer/number":
        return parse_number(task, raw)
    if task_type == "answer/number/interval":
        return parse_number_interval(task, raw)
    if task_type == "answer/string":
        return parse_string(task, raw)
    if task_type == "answer/string/multiple":
        return parse_string_multiple(task, raw)
    if task_type == "answer/order":
        return parse_order(task, raw)
    if task_type == "answer/match":
        return parse_match(task, raw)
    if task_type == "answer/groups":
        return parse_groups(task, raw)

    print(
        f"✗ Неизвестный тип ответа: {task_type}. "
        "Введи готовый JSON-ответ, например: "
        '{"@answer_type": "..."}'
    )
    return None


# ---------------------------------------------------------------------------
# Проверка и отображение ответов
# ---------------------------------------------------------------------------


def _option_ids(task: dict[str, Any]) -> list[str]:
    options = (task.get("answer") or {}).get("options") or []
    return [str(option.get("id")) for option in options]


def validate_answer_payload(
    task: dict[str, Any], payload: dict[str, Any]
) -> tuple[bool, str]:
    """Проверить, что payload соответствует типу задания и его вариантам."""
    if not isinstance(payload, dict):
        return False, "ответ не является JSON-объектом"

    task_type = answer_type(task)
    if payload.get("@answer_type") != task_type:
        return False, "не совпадает @answer_type"

    valid_ids = set(_option_ids(task))
    if task_type == "answer/single":
        if str(payload.get("id")) not in valid_ids:
            return False, "id варианта отсутствует среди вариантов"
        return True, ""

    if task_type == "answer/multiple":
        ids = payload.get("ids")
        if not isinstance(ids, list) or not ids:
            return False, "пустой список ids"
        if len(set(map(str, ids))) != len(ids):
            return False, "ids повторяются"
        if any(str(value) not in valid_ids for value in ids):
            return False, "неизвестный id варианта"
        return True, ""

    if task_type == "answer/number":
        values = payload.get("number")
        if not isinstance(values, list) or not values:
            return False, "пустой список number"
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in values):
            return False, "number должен содержать числа"
        return True, ""

    if task_type == "answer/number/interval":
        value = payload.get("number")
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            return False, "number должен быть числом или интервалом"
        if not str(value).strip():
            return False, "пустой интервал"
        return True, ""

    if task_type == "answer/string":
        values = payload.get("string")
        if not isinstance(values, list) or not values:
            return False, "пустой список string"
        if any(not str(value).strip() for value in values):
            return False, "пустая строка ответа"
        return True, ""

    if task_type == "answer/string/multiple":
        answers = payload.get("answers")
        if not isinstance(answers, list) or not answers:
            return False, "пустой список answers"
        for item in answers:
            if not isinstance(item, dict):
                return False, "элемент answers не объект"
            strings = item.get("strings")
            if not isinstance(strings, list) or not strings:
                return False, "пустой strings"
            if any(not str(value).strip() for value in strings):
                return False, "пустая строка ответа"
        return True, ""

    if task_type == "answer/order":
        ids = payload.get("ids_order")
        if not isinstance(ids, list) or not ids:
            return False, "пустой ids_order"
        if len(set(map(str, ids))) != len(ids):
            return False, "ids_order повторяются"
        if any(str(value) not in valid_ids for value in ids):
            return False, "неизвестный id варианта"
        if len(ids) != len(valid_ids):
            return False, "указаны не все варианты"
        return True, ""

    if task_type == "answer/match":
        matches = payload.get("match")
        if not isinstance(matches, dict) or not matches:
            return False, "пустой match"
        sources = {
            str(option.get("id"))
            for option in typed_options(task, "match/source")
        }
        targets = {
            str(option.get("id"))
            for option in typed_options(task, "match/target")
        }
        if set(map(str, matches)) != sources:
            return False, "сопоставлены не все источники"
        for values in matches.values():
            if not isinstance(values, list) or not values:
                return False, "пустое значение сопоставления"
            if any(str(value) not in targets for value in values):
                return False, "неизвестная цель сопоставления"
        return True, ""

    if task_type == "answer/groups":
        groups_payload = payload.get("groups")
        if not isinstance(groups_payload, list) or not groups_payload:
            return False, "пустой список groups"
        groups = {
            str(option.get("id"))
            for option in typed_options(task, "group")
        }
        all_options = (task.get("answer") or {}).get("options") or []
        items = {
            str(option.get("id"))
            for option in all_options
            if str(option.get("id")) not in groups
        }
        seen_groups: set[str] = set()
        assigned: list[str] = []
        for group_payload in groups_payload:
            if not isinstance(group_payload, dict):
                return False, "элемент groups не объект"
            group_id = str(group_payload.get("group_id"))
            if group_id not in groups:
                return False, "неизвестная группа"
            seen_groups.add(group_id)
            options_ids = group_payload.get("options_ids")
            if not isinstance(options_ids, list):
                return False, "options_ids не список"
            for item_id in options_ids:
                if str(item_id) not in items:
                    return False, "неизвестный элемент группы"
                assigned.append(str(item_id))
        if seen_groups != groups:
            return False, "указаны не все группы"
        if len(assigned) != len(set(assigned)):
            return False, "элемент назначен несколько раз"
        if set(assigned) != items:
            return False, "распределены не все элементы"
        return True, ""

    return False, "неизвестный тип ответа"


def _filtered_options(
    task: dict[str, Any],
    *,
    types: tuple[str, ...] | None = None,
    exclude_types: tuple[str, ...] | None = None,
) -> list[dict[str, Any]]:
    options = (task.get("answer") or {}).get("options") or []
    subset: list[dict[str, Any]] = []
    for option in options:
        option_type = str(option.get("type") or "")
        if types is not None and not any(
            value in option_type for value in types
        ):
            continue
        if exclude_types and any(
            value in option_type for value in exclude_types
        ):
            continue
        subset.append(option)
    return subset


def _find_option(
    task: dict[str, Any],
    option_id: Any,
    *,
    types: tuple[str, ...] | None = None,
    exclude_types: tuple[str, ...] | None = None,
) -> dict[str, Any] | None:
    for option in _filtered_options(
        task, types=types, exclude_types=exclude_types
    ):
        if str(option.get("id")) == str(option_id):
            return option
    return None


def _option_number(
    task: dict[str, Any],
    option_id: Any,
    *,
    types: tuple[str, ...] | None = None,
    exclude_types: tuple[str, ...] | None = None,
) -> str:
    """Номер варианта в списке вариантов задания."""
    subset = _filtered_options(task, types=types, exclude_types=exclude_types)
    for index, option in enumerate(subset, start=1):
        if str(option.get("id")) == str(option_id):
            return str(index)
    return str(option_id)


def _option_text_label(
    task: dict[str, Any],
    option_id: Any,
    *,
    types: tuple[str, ...] | None = None,
    exclude_types: tuple[str, ...] | None = None,
) -> str:
    """Текст варианта (или его id, если текста нет)."""
    option = _find_option(
        task, option_id, types=types, exclude_types=exclude_types
    )
    if not option:
        return str(option_id)
    text = str(option.get("text") or "").strip()
    content = option_content(option)
    if content and content != text:
        text = (text + " " + content).strip()
    text = re.sub(r"\s+", " ", text).strip()
    return text or f"id={option_id}"


def render_answer_payload(
    task: dict[str, Any],
    payload: dict[str, Any],
    *,
    text_answers: bool = False,
) -> str:
    """Показать ответ в виде, понятном человеку и модели."""
    task_type = answer_type(task) or str(payload.get("@answer_type") or "")

    if task_type == "answer/single":
        if text_answers:
            return _option_text_label(task, payload.get("id"))
        return _option_number(task, payload.get("id"))

    if task_type == "answer/multiple":
        ids = payload.get("ids") or []
        if text_answers:
            return "; ".join(
                _option_text_label(task, value) for value in ids
            )
        return ", ".join(_option_number(task, value) for value in ids)

    if task_type == "answer/order":
        ids = payload.get("ids_order") or []
        if text_answers:
            return " → ".join(
                _option_text_label(task, value) for value in ids
            )
        return " → ".join(_option_number(task, value) for value in ids)

    if task_type == "answer/number":
        values = payload.get("number")
        if isinstance(values, list):
            return "; ".join(str(value) for value in values)
        return str(values)

    if task_type == "answer/number/interval":
        return str(payload.get("number"))

    if task_type == "answer/string":
        values = payload.get("string") or []
        return " | ".join(str(value) for value in values)

    if task_type == "answer/string/multiple":
        answers = payload.get("answers") or []
        return " ||| ".join(
            " | ".join(str(value) for value in (item.get("strings") or []))
            for item in answers
            if isinstance(item, dict)
        )

    if task_type == "answer/match":
        matches = payload.get("match") or {}
        pairs: list[str] = []
        for source_id, target_ids in matches.items():
            if text_answers:
                source_label = _option_text_label(
                    task, source_id, types=("match/source",)
                )
                target_labels = [
                    _option_text_label(
                        task, value, types=("match/target",)
                    )
                    for value in (target_ids or [])
                ]
                pairs.append(
                    f"{source_label} → {', '.join(target_labels)}"
                )
                continue
            source_number = _option_number(
                task, source_id, types=("match/source",)
            )
            target_numbers = [
                _option_number(task, value, types=("match/target",))
                for value in (target_ids or [])
            ]
            pairs.append(f"{source_number}-{'/'.join(target_numbers)}")
        separator = "; " if text_answers else ", "
        return separator.join(pairs)

    if task_type == "answer/groups":
        parts: list[str] = []
        for group in payload.get("groups") or []:
            if not isinstance(group, dict):
                continue
            if text_answers:
                group_label = _option_text_label(
                    task, group.get("group_id"), types=("group",)
                )
                item_labels = [
                    _option_text_label(
                        task, value, exclude_types=("group",)
                    )
                    for value in (group.get("options_ids") or [])
                ]
                parts.append(
                    f"группа «{group_label}»: "
                    f"{', '.join(item_labels) or '—'}"
                )
                continue
            group_number = _option_number(
                task, group.get("group_id"), types=("group",)
            )
            item_numbers = [
                _option_number(task, value, exclude_types=("group",))
                for value in (group.get("options_ids") or [])
            ]
            parts.append(
                f"группа {group_number}: {', '.join(item_numbers)}"
            )
        return "; ".join(parts)

    return json.dumps(payload, ensure_ascii=False)


def _safe_render_answer(
    task: dict[str, Any],
    payload: dict[str, Any],
    *,
    text_answers: bool = False,
) -> str:
    try:
        return render_answer_payload(
            task, payload, text_answers=text_answers
        )
    except Exception:
        return json.dumps(payload, ensure_ascii=False)


def print_first_task_summary(
    tasks: list[tuple[dict[str, Any], dict[str, Any]]],
    answers: dict[str, dict[str, Any]] | None = None,
    extra_answers: dict[str, dict[str, Any]] | None = None,
    *,
    text_answers: bool = False,
) -> None:
    """Показать первый вопрос ЦДЗ и известные ответы по всем заданиям."""
    if not tasks:
        return

    answer_map = dict(answers or {})
    answer_map.update(extra_answers or {})
    first_task = tasks[0][1]
    first_id = str(first_task.get("id"))

    print("\n" + "#" * 80)
    print("ИТОГОВАЯ СВОДКА ЦДЗ")
    print("#" * 80)
    print("\nПервый вопрос ЦДЗ:")
    print_task(first_task, 1, len(tasks))

    first_payload = answer_map.get(first_id)
    if first_payload:
        print(
            "\nОтвет на первый вопрос: "
            + _safe_render_answer(
                first_task, first_payload, text_answers=text_answers
            )
        )
    else:
        print("\nОтвет на первый вопрос: неизвестен.")

    print("\nОтветы по всем заданиям ЦДЗ:")
    for number, (_group, task) in enumerate(tasks, start=1):
        task_id = str(task.get("id"))
        payload = answer_map.get(task_id)
        if payload:
            answer_text = _safe_render_answer(
                task, payload, text_answers=text_answers
            )
        else:
            answer_text = "неизвестен"
        print(f"  {number}. {answer_text}")


def _external_option_line(option: dict[str, Any], index: int) -> str:
    text = str(option.get("text") or "").strip()
    content = option_content(option)
    if content and content != text:
        text = (text + " " + content).strip()
    return f"{index}. id={option.get('id')} — {text or '(без текста)'}"


def _external_options_block(task: dict[str, Any]) -> str:
    task_type = answer_type(task)
    options = (task.get("answer") or {}).get("options") or []
    if not options:
        return ""

    if task_type == "answer/match":
        sources = typed_options(task, "match/source")
        targets = typed_options(task, "match/target")
        if sources and targets:
            lines = ["Источники (слева):"]
            for index, option in enumerate(sources, start=1):
                lines.append(_external_option_line(option, index))
            lines.append("Цели (справа):")
            for index, option in enumerate(targets, start=1):
                lines.append(_external_option_line(option, index))
            return "\n".join(lines)

    if task_type == "answer/groups":
        groups = typed_options(task, "group")
        group_ids = {str(group.get("id")) for group in groups}
        items = [
            option
            for option in options
            if str(option.get("id")) not in group_ids
        ]
        if groups and items:
            lines = ["Группы:"]
            for index, option in enumerate(groups, start=1):
                lines.append(_external_option_line(option, index))
            lines.append("Элементы:")
            for index, option in enumerate(items, start=1):
                lines.append(_external_option_line(option, index))
            return "\n".join(lines)

    lines = ["Варианты ответа:"]
    for index, option in enumerate(options, start=1):
        lines.append(_external_option_line(option, index))
    return "\n".join(lines)


def external_answer_schema(task_type: str) -> str:
    schemas = {
        "answer/single": (
            '{"@answer_type": "answer/single", "id": "<id варианта>"}'
        ),
        "answer/multiple": (
            '{"@answer_type": "answer/multiple", '
            '"ids": ["<id варианта>", "..."]}'
        ),
        "answer/number": (
            '{"@answer_type": "answer/number", "number": [<число>]}'
        ),
        "answer/number/interval": (
            '{"@answer_type": "answer/number/interval", '
            '"number": "<число или интервал>"}'
        ),
        "answer/string": (
            '{"@answer_type": "answer/string", "string": ["<текст>"]}'
        ),
        "answer/string/multiple": (
            '{"@answer_type": "answer/string/multiple", "answers": '
            '[{"strings": ["<текст>", "..."]}]}'
        ),
        "answer/order": (
            '{"@answer_type": "answer/order", '
            '"ids_order": ["<id варианта>", "..."]}'
        ),
        "answer/match": (
            '{"@answer_type": "answer/match", "match": '
            '{"<id источника>": ["<id цели>", "..."]}}'
        ),
        "answer/groups": (
            '{"@answer_type": "answer/groups", "groups": '
            '[{"group_id": "<id группы>", '
            '"options_ids": ["<id элемента>", "..."]}]}'
        ),
    }
    return schemas.get(
        task_type, '{"@answer_type": "<тип>", "...": "..."}'
    )


def build_external_prompt(
    tasks: list[dict[str, Any]],
    *,
    subject: str = "",
    title: str = "",
    wrong_answers: dict[str, list[dict[str, Any]]] | None = None,
) -> str:
    """Собрать промт для внешней нейросети с точным форматом ответов."""
    lines = [
        "Реши задания школьного теста.",
        "Верни ТОЛЬКО один JSON-объект без markdown, комментариев и "
        "текста вокруг.",
        "Ключи — числовые id заданий. Значения — ответы по указанной схеме.",
        "Не меняй id вариантов и не придумывай новые id.",
        "Если задание невозможно решить — поставь null.",
        "",
    ]
    if subject:
        lines.append(f"Предмет: {subject}")
    if title:
        lines.append(f"Тест: {title}")
    lines.append("")

    for task in tasks:
        task_id = str(task.get("id"))
        task_type = answer_type(task)
        lines.append(f"### Задание {task_id}")
        lines.append(f"Тип ответа: {task_type}")
        lines.append("Условие:")
        lines.append(format_question(task))

        options_block = _external_options_block(task)
        if options_block:
            lines.append(options_block)

        image_urls: list[str] = []
        _collect_image_urls(task.get("question_elements") or [], image_urls)
        if image_urls:
            lines.append("Изображения (URL):")
            for url in image_urls[:6]:
                lines.append(
                    urllib.parse.urljoin(UCHEBNIK_BASE + "/", url)
                )

        records = (wrong_answers or {}).get(task_id) or []
        wrong_lines: list[str] = []
        for record in records:
            answer = record.get("answer") if isinstance(record, dict) else None
            if isinstance(answer, dict) and answer:
                wrong_lines.append(
                    "- " + render_answer_payload(task, answer)
                )
        if wrong_lines:
            lines.append(
                "Эти ответы уже были отправлены и оказались неверными. "
                "Не повторяй их:"
            )
            lines.extend(wrong_lines)

        lines.append("Схема ответа:")
        lines.append(external_answer_schema(task_type))
        lines.append("")

    lines.append(
        "Итог: один JSON-объект вида "
        '{"<id задания>": <ответ>, ...}. Никакого текста кроме JSON.'
    )
    return "\n".join(lines)


def save_external_prompt(text: str, challenge_id: str) -> Path:
    directory = ROOT / "answers"
    directory.mkdir(parents=True, exist_ok=True)
    suffix = safe_filename(str(challenge_id or "cdz"), limit=30)
    path = directory / f"external_prompt_{suffix}.txt"
    _atomic_write_text(path, text + "\n")
    return path


def _collect_image_urls(value: Any, urls: list[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in ("url", "relative_url", "preview_url") and isinstance(item, str):
                if item.startswith(("http://", "https://", "/")):
                    urls.append(item)
            else:
                _collect_image_urls(item, urls)
    elif isinstance(value, list):
        for item in value:
            _collect_image_urls(item, urls)


def print_and_save_external_prompt(
    tasks: list[dict[str, Any]],
    *,
    challenge_id: str,
    subject: str = "",
    title: str = "",
    wrong_answers: dict[str, list[dict[str, Any]]] | None = None,
) -> None:
    """Сохранить и напечатать промт для внешней нейросети."""
    if not tasks:
        return
    prompt = build_external_prompt(
        tasks,
        subject=subject,
        title=title,
        wrong_answers=wrong_answers,
    )
    path = save_external_prompt(prompt, challenge_id)
    logger.info(
        "Промт для внешней нейросети сохранён: %s (заданий: %s)",
        path,
        len(tasks),
    )
    print(
        "\nПромт для внешней нейросети сохранён: "
        f"{path.relative_to(ROOT)}"
    )
    print(
        "Полученный JSON можно сохранить в файл и передать при следующем "
        "запуске через --answers <файл>."
    )
    print("=" * 80)
    print(prompt)
    print("=" * 80)


# ---------------------------------------------------------------------------
# Отправка ответа
# ---------------------------------------------------------------------------


def submit_answer_with_feedback(
    session: requests.Session,
    auth: UchebnikSession,
    task_id: Any,
    attempt_id: Any,
    payload: dict[str, Any],
    *,
    dry_run: bool = False,
    quiet: bool = False,
) -> tuple[bool, dict[str, Any] | None]:
    """Отправить ответ и вернуть JSON-фидбек, если сервер его прислал."""
    body = {
        "challenge_task_id": int(task_id),
        "challenge_attempt_id": (
            int(attempt_id) if attempt_id is not None else None
        ),
        "answer": payload,
    }
    logger.debug(
        "submit_answer: task_id=%s, attempt_id=%s, payload=%s",
        task_id,
        attempt_id,
        json.dumps(payload, ensure_ascii=False)[:200],
    )

    if dry_run:
        print("\n[dry-run] Ответ не отправлен:")
        print(json.dumps(body, ensure_ascii=False, indent=2))
        logger.info("dry-run: ответ для задания %s не отправлен", task_id)
        return True, None

    boundary = "----geckoformboundary" + uuid.uuid4().hex
    body_str = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="request"; filename="blob"\r\n'
        "Content-Type: application/json\r\n\r\n"
        + json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        + f"\r\n--{boundary}--\r\n"
    )
    body_bytes = body_str.encode("utf-8")

    def send() -> requests.Response:
        headers = {
            **test_headers(auth),
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        }
        return session.post(
            ANSWER_URL, headers=headers, data=body_bytes, timeout=30
        )

    logger.info(
        "Отправляю ответ: task_id=%s, attempt_id=%s", task_id, attempt_id
    )
    try:
        ensure_uchebnik_token(session, auth)
        resp = send()
        if resp.status_code == 401:
            logger.warning(
                "submit_answer: HTTP 401 для задания %s — обновляю "
                "токен библиотеки",
                task_id,
            )
            refresh_uchebnik_session(session, auth)
            resp = send()
    except requests.RequestException as exc:
        logger.warning(
            "submit_answer: сетевая ошибка для задания %s: %s", task_id, exc
        )
        print(f"✗ Сетевая ошибка: {exc}")
        return False, None
    except CdzError as exc:
        logger.warning(
            "submit_answer: ошибка отправки задания %s: %s", task_id, exc
        )
        print(f"✗ Не удалось отправить ответ: {exc}")
        return False, None

    logger.debug(
        "submit_answer: HTTP %s, ответ: %s",
        resp.status_code,
        (resp.text or "").strip()[:200],
    )
    if not resp.ok:
        logger.warning(
            "submit_answer: HTTP %s для задания %s: %s",
            resp.status_code,
            task_id,
            (resp.text or "")[:500],
        )
        print(f"✗ Сервер отклонил ответ: HTTP {resp.status_code}")
        return False, None

    text = (resp.text or "").strip()
    feedback: dict[str, Any] | None = None
    if text:
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            feedback = parsed
    logger.info(
        "Ответ отправлен: task_id=%s, HTTP %s", task_id, resp.status_code
    )
    if not quiet:
        if text:
            print(
                f"✓ Ответ отправлен (HTTP {resp.status_code}): {text[:300]}"
            )
        else:
            print(f"✓ Ответ отправлен (HTTP {resp.status_code})")
    return True, feedback


def submit_answer(
    session: requests.Session,
    auth: UchebnikSession,
    task_id: Any,
    attempt_id: Any,
    payload: dict[str, Any],
    *,
    dry_run: bool = False,
) -> bool:
    ok, _feedback = submit_answer_with_feedback(
        session,
        auth,
        task_id,
        attempt_id,
        payload,
        dry_run=dry_run,
    )
    return ok


# ---------------------------------------------------------------------------
# Интерактивное прохождение
# ---------------------------------------------------------------------------


def ask_complete() -> bool:
    while True:
        raw = input(
            "\nЗавершить попытку и отправить её на проверку? [y/N]: "
        ).strip().lower()
        if not raw:
            return False
        if raw in ("y", "yes", "д", "да"):
            return True
        if raw in ("n", "no", "н", "нет"):
            return False


def run_attempt(
    session: requests.Session,
    auth: UchebnikSession,
    attempt: dict[str, Any],
    *,
    challenge_id: str,
    save_path: Path | None = None,
    already_answered: dict[str, Any] | None = None,
    dry_run: bool = False,
    complete_mode: str = "ask",
    task_numbers: set[int] | None = None,
    text_answers: bool = False,
    subject_hint: str = "",
    title_hint: str = "",
) -> None:
    attempt_id = attempt.get("challenge_attempt_id") or attempt.get("id")
    if not attempt_id:
        raise CdzError("В файле попытки нет challenge_attempt_id.")

    tasks = all_tasks(attempt)
    if not tasks:
        raise CdzError("В попытке нет заданий.")
    ensure_task_numbers(task_numbers, len(tasks))

    already_answered = already_answered or {}
    had_answers_before = bool(already_answered)
    submitted = 0
    skipped = 0
    failed = 0

    def show_final_summary() -> None:
        try:
            bank = load_answer_bank(ANSWER_BANK_PATH)
        except CdzError:
            bank = {}
        print_first_task_summary(
            tasks, bank, already_answered, text_answers=text_answers
        )
        known = {str(key): value for key, value in bank.items()}
        known.update(
            {str(key): value for key, value in already_answered.items()}
        )
        unresolved_for_prompt = [
            task
            for number, (_group, task) in enumerate(tasks, start=1)
            if (task_numbers is None or number in task_numbers)
            and str(task.get("id")) not in known
        ]
        if unresolved_for_prompt:
            try:
                wrong_known = load_wrong_answers(WRONG_ANSWERS_PATH)
            except CdzError:
                wrong_known = {}
            print_and_save_external_prompt(
                unresolved_for_prompt,
                challenge_id=challenge_id,
                subject=subject_hint,
                title=title_hint,
                wrong_answers=wrong_known,
            )

    print(f"\nВ попытке {len(tasks)} заданий. Попытка №{attempt_id}.")
    if task_numbers is not None:
        print(
            "Выполняю только задания: "
            f"{format_task_numbers(task_numbers)}."
        )
    print("Enter — пропустить задание, q — выйти, ? — помощь.")

    raw = ""
    for number, (_group, task) in enumerate(tasks, start=1):
        if task_numbers is not None and number not in task_numbers:
            continue
        task_id = task.get("id")
        if str(task_id) in already_answered and not dry_run:
            print(
                f"\nЗадание {number}/{len(tasks)} (id {task_id}) "
                "уже было отправлено ранее — пропускаю."
            )
            continue

        print_task(task, number, len(tasks))
        task_type = answer_type(task)
        instruction = TYPE_INSTRUCTIONS.get(
            task_type, "Введи JSON-ответ вручную."
        )
        print(f"\n{instruction}")

        while True:
            raw = input("Ответ: ").strip()
            if raw.lower() == "q":
                print("Выход из прохождения.")
                break
            if raw == "?":
                print(HELP_TEXT)
                continue
            if not raw:
                print("→ Пропущено.")
                skipped += 1
                break

            payload = build_answer(task, raw)
            if payload is None:
                continue

            if submit_answer(
                session,
                auth,
                task_id,
                attempt_id,
                payload,
                dry_run=dry_run,
            ):
                submitted += 1
                if not dry_run:
                    already_answered[str(task_id)] = payload
                    update_saved_answers(save_path, task_id, payload)
            else:
                failed += 1
            break

        if raw.lower() == "q":
            break

    print("\n" + "=" * 80)
    if dry_run:
        print(
            f"Итог (dry-run): подготовлено {submitted}, пропущено {skipped}, "
            f"с ошибкой {failed}."
        )
    else:
        print(
            f"Итог: отправлено {submitted}, пропущено {skipped}, "
            f"с ошибкой {failed}."
        )
    logger.info(
        "Итог ручного прохождения: отправлено=%s, пропущено=%s, "
        "ошибок=%s, dry_run=%s",
        submitted,
        skipped,
        failed,
        dry_run,
    )

    if dry_run:
        print("Режим dry-run: ничего не отправлено и попытка не завершена.")
        show_final_summary()
        return

    if submitted == 0 and not had_answers_before:
        print("Не отправлено ни одного ответа — завершать попытку не буду.")
        show_final_summary()
        return

    should_complete = complete_mode == "yes"
    if complete_mode == "ask":
        should_complete = ask_complete()
    if not should_complete:
        print("Попытка не завершена. Ответы уже сохранены в ЦДЗ.")
        if challenge_id:
            print(
                "Открыть ЦДЗ: "
                f"{UCHEBNIK_BASE}/exam/challenge/{challenge_id}"
            )
        show_final_summary()
        return

    if not challenge_id:
        print(
            "⚠ Неизвестен challenge_id — не могу завершить попытку. "
            "Ответы при этом уже отправлены. Заверши ЦДЗ вручную на сайте."
        )
        show_final_summary()
        return

    print("\nЗавершаю попытку...")
    result = complete_attempt(session, auth, challenge_id)
    if result is not None:
        print("✓ Попытка завершена.")
        if result:
            print(json.dumps(result, ensure_ascii=False, indent=2)[:2000])
    show_final_summary()


def format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours} ч {minutes} мин"
    if minutes:
        return f"{minutes} мин {secs} сек"
    return f"{secs} сек"


def attempt_started_monotonic(attempt: dict[str, Any]) -> float:
    """Момент старта попытки в шкале time.monotonic()."""
    started = time.monotonic()
    raw = attempt.get("challenge_attempt_started_at")
    if not isinstance(raw, str) or not raw:
        return started
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        now = datetime.now(parsed.tzinfo) if parsed.tzinfo else datetime.now()
        elapsed = max(0.0, (now - parsed).total_seconds())
    except ValueError:
        return started
    return started - elapsed


def build_pacing_schedule(
    attempt: dict[str, Any],
    task_count: int,
    duration_minutes: float,
    jitter_minutes: float,
) -> tuple[list[float], float, float]:
    """Распределить отправку ответов на заданное время."""
    if duration_minutes <= 0 or task_count <= 0:
        return [], 0.0, 0.0

    base = float(duration_minutes) * 60
    jitter = max(0.0, float(jitter_minutes)) * 60
    if jitter:
        total = random.uniform(max(0.0, base - jitter), base + jitter)
    else:
        total = base
    if total <= 0:
        return [], 0.0, 0.0

    started = attempt_started_monotonic(attempt)
    weights = [random.uniform(0.5, 1.5) for _ in range(task_count)]
    scale = total / sum(weights)
    elapsed = 0.0
    slots: list[float] = []
    for weight in weights:
        elapsed += weight * scale
        slots.append(started + elapsed)
    return slots, started + total, total


def wait_until(deadline: float, label: str = "") -> None:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return
    if label:
        print(f"⏳ {label}: {format_duration(remaining)}.")
    last_report = time.monotonic()
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(remaining, 30.0))
        now = time.monotonic()
        if now - last_report >= 60:
            left = deadline - now
            if left > 0:
                print(f"   осталось {format_duration(left)}.")
            last_report = now


def run_auto(
    session: requests.Session,
    auth: UchebnikSession,
    *,
    challenge_id: str,
    attempt: dict[str, Any] | None,
    item: CdzItem | None,
    player: dict[str, Any] | None,
    save_path: Path | None,
    already_answered: dict[str, Any] | None = None,
    source_attempt_id: int | None = None,
    answers_file: str | None = None,
    dry_run: bool = False,
    complete_mode: str = "auto",
    save_answers: bool = True,
    platform: bool = True,
    duration_minutes: float = 0.0,
    duration_jitter_minutes: float = 0.0,
    title_hint: str = "",
    subject_hint: str = "",
    task_numbers: set[int] | None = None,
    text_answers: bool = False,
    preview_mode: str = PREVIEW_MODE,
    preview_oracle: bool = False,
    preview_candidates_file: str | None = None,
    preview_oracle_rounds: int = PREVIEW_ORACLE_MAX_ROUNDS,
    preview_oracle_max_requests: int = PREVIEW_ORACLE_MAX_REQUESTS,
) -> None:
    if preview_mode not in PREVIEW_MODES:
        raise CdzError(f"Неизвестный preview-режим: {preview_mode}")
    if preview_oracle and dry_run:
        raise CdzError(
            "--preview-oracle нельзя использовать вместе с --dry-run."
        )
    if preview_oracle and not platform:
        raise CdzError(
            "--preview-oracle нельзя использовать вместе с --no-platform."
        )
    if preview_oracle and preview_oracle_rounds < 1:
        raise CdzError(
            "Максимум раундов preview-oracle должен быть >= 1."
        )
    if preview_oracle and preview_oracle_max_requests < 1:
        raise CdzError(
            "Максимум запросов preview-oracle должен быть >= 1."
        )

    already_answered = {
        str(key): value for key, value in (already_answered or {}).items()
    }

    attempts, _context_id = fetch_my_attempts(session, auth, challenge_id)
    source = select_source_attempt(attempts, source_attempt_id)
    if source_attempt_id is not None and source is None:
        raise CdzError(
            f"Среди завершённых попыток нет попытки {source_attempt_id}."
        )

    source_result: dict[str, Any] | None = None
    source_answers: dict[str, dict[str, Any]] = {}
    source_wrong: dict[str, dict[str, Any]] = {}
    if source:
        source_result = fetch_attempt_result(
            session,
            auth,
            challenge_id,
            source.get("attempt_id"),
        )
        if source_result:
            source_answers = extract_correct_answers(source_result)
            source_wrong = extract_wrong_answers(source_result)
            print(
                "Источник ответов: попытка "
                f"{source.get('attempt_id')} "
                f"({source.get('got_score')}/{source.get('max_score')}), "
                f"верных ответов: {len(source_answers)}."
            )
            if source_wrong:
                print(
                    "Неверных ответов в источнике: "
                    f"{len(source_wrong)} — учту их в промпте для внешней "
                    "нейросети."
                )
        else:
            print(
                "⚠ Результаты попытки-источника пока недоступны. "
                "Буду использовать только банк ответов."
            )

    with _DATA_LOCK:
        wrong_known = load_wrong_answers(WRONG_ANSWERS_PATH)
        for task_id, record in source_wrong.items():
            merge_wrong_answer(wrong_known, task_id, record)
        if save_answers and source_wrong and not dry_run:
            save_wrong_answers(WRONG_ANSWERS_PATH, wrong_known)
            print(
                "История ошибок обновлена: "
                f"{WRONG_ANSWERS_PATH.relative_to(ROOT)} "
                f"(+{len(source_wrong)})."
            )

    known = load_answer_bank(ANSWER_BANK_PATH)
    known.update(source_answers)

    if answers_file:
        explicit = load_answer_bank(Path(answers_file).expanduser())
        known.update(explicit)
        print(
            f"Дополнительный файл ответов: {answers_file} "
            f"({len(explicit)} шт.)."
        )

    if attempt is None:
        if dry_run:
            if not source_result:
                raise CdzError(
                    "Для dry-run без сохранённой попытки нужна завершённая "
                    "попытка-источник с доступными результатами."
                )
            attempt = {
                "challenge_test_groups": source_result.get("results") or []
            }
        else:
            if not item or not player:
                raise CdzError("Не удалось подготовить запуск новой попытки.")
            print("\nНачинаю новую попытку...")
            attempt = start_attempt(session, auth, challenge_id, player)
            recovered = extract_attempt_answers(attempt)
            if recovered:
                print(
                    "⚠ Сервер вернул уже начатую попытку: "
                    f"введено {format_answers_count(len(recovered))}."
                )
                for task_id, payload in recovered.items():
                    already_answered.setdefault(task_id, payload)
            save_path, saved_answers = save_attempt_with_recovered_answers(
                item,
                challenge_id,
                attempt,
                recovered,
            )
            if saved_answers and not recovered:
                already_answered.update(saved_answers)
            print(f"Попытка сохранена: {save_path.relative_to(ROOT)}")

    tasks = all_tasks(attempt)
    if not tasks:
        raise CdzError("В попытке нет заданий.")
    ensure_task_numbers(task_numbers, len(tasks))

    preview_candidates: dict[str, list[dict[str, Any]]] | None = None
    if preview_oracle and preview_candidates_file:
        candidate_tasks = {
            str(task.get("id")): task for _group, task in tasks
        }
        preview_candidates = load_preview_candidates_file(
            Path(preview_candidates_file).expanduser(), candidate_tasks
        )

    subject = subject_hint or (item.subject if item else "")
    title = title_hint or (item.title if item else "")

    def show_final_summary() -> None:
        print_first_task_summary(
            tasks, known, already_answered, text_answers=text_answers
        )
        unresolved_for_prompt = [
            task
            for number, (_group, task) in enumerate(tasks, start=1)
            if (task_numbers is None or number in task_numbers)
            and str(task.get("id")) not in already_answered
            and str(task.get("id")) not in known
        ]
        if unresolved_for_prompt:
            print_and_save_external_prompt(
                unresolved_for_prompt,
                challenge_id=challenge_id,
                subject=subject,
                title=title,
                wrong_answers=wrong_known,
            )

    pending_tasks = [
        task
        for number, (_group, task) in enumerate(tasks, start=1)
        if (task_numbers is None or number in task_numbers)
        and str(task.get("id")) not in already_answered
    ]

    challenge_info: dict[str, Any] = {}
    if challenge_id and pending_tasks:
        missing_before_platform = [
            task
            for task in pending_tasks
            if str(task.get("id")) not in known
        ]
        if missing_before_platform:
            challenge_info = (
                get_challenge_info(session, auth, challenge_id) or {}
            )
            if not title:
                title = str(challenge_info.get("title") or "")
            if platform:
                platform_answers = fetch_platform_answers(
                    session,
                    auth,
                    challenge_id,
                    tasks,
                    title=title,
                    fallback_title=str(challenge_info.get("title") or ""),
                    subject_ids=challenge_info.get("subject_ids") or [],
                    preview_mode=preview_mode,
                    preview_oracle=preview_oracle,
                    preview_candidates=preview_candidates,
                    preview_oracle_rounds=preview_oracle_rounds,
                    preview_oracle_max_requests=preview_oracle_max_requests,
                )
                if platform_answers:
                    known.update(platform_answers)
                    if save_answers and not dry_run:
                        with _DATA_LOCK:
                            bank = load_answer_bank(ANSWER_BANK_PATH)
                            added = sum(
                                1
                                for key, value in platform_answers.items()
                                if bank.get(key) != value
                            )
                            if added:
                                bank.update(platform_answers)
                                save_answer_bank(ANSWER_BANK_PATH, bank)
                                print(
                                    "Банк ответов обновлён ответами "
                                    "платформы: "
                                    f"{ANSWER_BANK_PATH.relative_to(ROOT)} "
                                    f"(+{added})."
                                )

    task_ids = [str(task.get("id")) for _group, task in tasks]
    known_count = sum(1 for task_id in task_ids if task_id in known)
    wrong_count = sum(1 for task_id in task_ids if wrong_known.get(task_id))
    print(
        f"\nЗаданий: {len(tasks)}; известных ответов: {known_count}; "
        f"прошлых ошибок: {wrong_count}."
    )
    if task_numbers is not None:
        print(
            "Диапазон заданий: "
            f"{format_task_numbers(task_numbers)}; "
            f"к выполнению: {len(pending_tasks)}."
        )

    unresolved_tasks = [
        task for task in pending_tasks if str(task.get("id")) not in known
    ]
    if unresolved_tasks:
        print(
            f"Без готового ответа заданий: {len(unresolved_tasks)} — "
            "в конце будет выведен промт для внешней нейросети."
        )
    logger.info(
        "Автопрохождение: challenge_id=%s, заданий=%s, к выполнению=%s, "
        "неизвестно=%s",
        challenge_id,
        len(tasks),
        len(pending_tasks),
        len(unresolved_tasks),
    )

    attempt_id = attempt.get("challenge_attempt_id") or attempt.get("id")

    slots, _deadline, total_seconds = build_pacing_schedule(
        attempt,
        len(pending_tasks),
        duration_minutes,
        duration_jitter_minutes,
    )
    slot_by_task = {
        str(task.get("id")): slot
        for task, slot in zip(pending_tasks, slots)
    }
    if total_seconds and not dry_run:
        print(
            f"⏱ План прохождения: {format_duration(total_seconds)} "
            f"(база {duration_minutes:g} мин, "
            f"отклонение ±{duration_jitter_minutes:g} мин)."
        )

    submitted = 0
    skipped = 0
    failed = 0
    unresolved = 0

    for number, (_group, task) in enumerate(tasks, start=1):
        if task_numbers is not None and number not in task_numbers:
            continue
        task_id = str(task.get("id"))
        slot = slot_by_task.get(task_id)
        if slot is not None and not dry_run:
            wait_until(
                slot,
                f"Пауза перед заданием {number}/{len(tasks)}",
            )
        print_task(task, number, len(tasks))

        if task_id in already_answered:
            print("\n→ Ответ уже был отправлен ранее — пропускаю.")
            skipped += 1
            continue

        payload = known.get(task_id)
        if not payload:
            print("\n✗ Ответ для этого задания неизвестен — пропускаю.")
            skipped += 1
            unresolved += 1
            continue

        print("\nОтвет: " + json.dumps(payload, ensure_ascii=False))
        if submit_answer(
            session,
            auth,
            task.get("id"),
            attempt_id,
            payload,
            dry_run=dry_run,
        ):
            submitted += 1
            if not dry_run:
                already_answered[task_id] = payload
                update_saved_answers(save_path, task.get("id"), payload)
        else:
            failed += 1
            unresolved += 1

    print("\n" + "=" * 80)
    if dry_run:
        print(
            f"Итог (dry-run): готово к отправке {submitted}, "
            f"пропущено {skipped}, с ошибкой {failed}."
        )
        print("Режим dry-run: попытка не создавалась и ничего не отправлено.")
        show_final_summary()
        return

    answered_total = sum(
        1 for task_id in task_ids if task_id in already_answered
    )
    all_answered = answered_total == len(tasks)
    print(
        f"Итог: отправлено {submitted}, пропущено {skipped}, "
        f"с ошибкой {failed}; решено {answered_total} из {len(tasks)}."
    )
    logger.info(
        "Итог auto: отправлено=%s, пропущено=%s, ошибок=%s, "
        "решено=%s/%s",
        submitted,
        skipped,
        failed,
        answered_total,
        len(tasks),
    )

    if not all_answered:
        print(
            "⚠ Не на все задания есть ответы. "
            "Чтобы не завершать ЦДЗ частично, попытка оставлена открытой."
        )
        if complete_mode != "yes":
            show_final_summary()
            return
        print("Завершение включено явно через --complete yes.")

    should_complete = False
    if complete_mode == "yes":
        should_complete = True
    elif complete_mode == "ask":
        should_complete = ask_complete()
    elif complete_mode == "auto":
        should_complete = all_answered

    if not should_complete:
        print("Попытка не завершена. Ответы уже сохранены в ЦДЗ.")
        if challenge_id:
            print(
                "Открыть ЦДЗ: "
                f"{UCHEBNIK_BASE}/exam/challenge/{challenge_id}"
            )
        show_final_summary()
        return

    if not challenge_id:
        print(
            "⚠ Неизвестен challenge_id — не могу завершить попытку. "
            "Заверши ЦДЗ вручную на сайте."
        )
        show_final_summary()
        return

    print("\nЗавершаю попытку...")
    result = complete_attempt(session, auth, challenge_id)
    if result is None:
        show_final_summary()
        return
    print("✓ Попытка завершена.")
    if result:
        print(json.dumps(result, ensure_ascii=False, indent=2)[:2000])

    final_result = fetch_attempt_result(
        session, auth, challenge_id, attempt_id
    )
    print_result_summary(final_result)

    verified = extract_correct_answers(final_result) if final_result else {}
    known.update(verified)

    if save_answers and final_result:
        with _DATA_LOCK:
            if verified:
                merged = load_answer_bank(ANSWER_BANK_PATH)
                merged.update(verified)
                save_answer_bank(ANSWER_BANK_PATH, merged)
                print(
                    "Банк ответов обновлён проверенными ответами: "
                    f"{ANSWER_BANK_PATH.relative_to(ROOT)} "
                    f"(+{len(verified)})."
                )

            actual_wrong = extract_wrong_answers(final_result)
            wrong_bank = load_wrong_answers(WRONG_ANSWERS_PATH)
            for task_id, record in actual_wrong.items():
                merge_wrong_answer(wrong_bank, task_id, record)
            for task_id, payload in verified.items():
                forget_wrong_answer(wrong_bank, task_id, payload)
            if actual_wrong or wrong_bank:
                save_wrong_answers(WRONG_ANSWERS_PATH, wrong_bank)
            if actual_wrong:
                print(
                    "История ошибок обновлена: "
                    f"{WRONG_ANSWERS_PATH.relative_to(ROOT)} "
                    f"(+{len(actual_wrong)})."
                )

    show_final_summary()


# ---------------------------------------------------------------------------
# Команды CLI
# ---------------------------------------------------------------------------


def parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise CdzError(
            f"Дата {value!r} в неверном формате. Нужно YYYY-MM-DD."
        ) from exc


def resolve_period(args: argparse.Namespace) -> tuple[date, date]:
    today = date.today()
    single = parse_date(getattr(args, "date", None))
    if single:
        return single, single

    date_from = parse_date(getattr(args, "date_from", None))
    date_to = parse_date(getattr(args, "date_to", None))

    if date_from and not date_to:
        date_to = date_from
    if date_to and not date_from:
        date_from = date_to
    if not date_from:
        date_from = today - timedelta(days=14)
    if not date_to:
        date_to = today + timedelta(days=7)
    if date_from > date_to:
        date_from, date_to = date_to, date_from
    return date_from, date_to


def fetch_library_materials(
    session: requests.Session,
    auth: UchebnikSession,
    *,
    grade: int | None = None,
    tag: str | None = None,
    alias: str | None = None,
    search: str | None = None,
    page: int = 1,
    per_page: int = 20,
) -> dict[str, Any]:
    """Поиск материалов в библиотеке МЭШ."""
    params: dict[str, Any] = {"page": page, "per_page": per_page}
    if grade is not None:
        params["class_level_ids"] = str(grade)
    if tag:
        params["tags"] = tag
    if alias:
        params["aliases"] = alias
    if search:
        params["search"] = search

    def request() -> requests.Response:
        headers = test_headers(auth)
        headers["X-Mes-Subsystem"] = "library"
        return session.get(
            LIBRARY_SEARCH_URL, headers=headers, params=params, timeout=60
        )

    ensure_uchebnik_token(session, auth)
    resp = request()
    if resp.status_code == 401:
        refresh_uchebnik_session(session, auth)
        resp = request()
    check_response(resp, "Поиск в библиотеке МЭШ")
    try:
        return resp.json()
    except ValueError as exc:
        raise CdzError("Библиотека вернула не JSON.") from exc


def cmd_library(args: argparse.Namespace) -> int:
    cfg = load_config()
    session = make_session(cfg.token)
    auth = authenticate_uchebnik(session, cfg)
    data = fetch_library_materials(
        session,
        auth,
        grade=args.grade,
        tag=args.tag,
        alias=args.alias,
        search=args.search,
        page=args.page,
        per_page=args.per_page,
    )

    page = data.get("page") or {}
    total = page.get("total_entities") or 0
    items = data.get("data") or []
    print(f"Найдено материалов: {total}.")
    for index, item in enumerate(items, start=1):
        name = item.get("name") or item.get("title") or ""
        tags = ", ".join(
            str(tag.get("name") or tag)
            for tag in (item.get("tags") or [])
        )
        classes = ", ".join(item.get("class_level_ids") or [])
        print(
            f"{index:3}. {item.get('id')}  {item.get('type') or item.get('alias')}"
            f"  {name}"
        )
        details = []
        if classes:
            details.append(f"классы: {classes}")
        if tags:
            details.append(f"теги: {tags}")
        if item.get("uuid"):
            details.append(f"uuid: {item['uuid']}")
        if details:
            print("     " + "; ".join(details))
    if total > len(items):
        print(
            f"... показано {len(items)} из {total}; "
            "следующая страница — --page."
        )
    return 0


def load_cdz_progress_safe(
    session: requests.Session,
    cfg: Config,
    items: list[CdzItem],
    workers: int,
) -> dict[tuple[int, str], dict[str, Any]]:
    """Загрузить прогресс, не прерывая список из-за ошибки сети."""
    try:
        auth = authenticate_uchebnik(session, cfg)
        return collect_cdz_progress(session, cfg, auth, items, workers=workers)
    except Exception as exc:  # noqa: BLE001
        print(
            f"⚠ Не удалось загрузить баллы: {exc}",
            file=sys.stderr,
        )
        return {}


def cmd_list(args: argparse.Namespace) -> int:
    cfg = load_config()
    session = make_session(cfg.token)
    date_from, date_to = resolve_period(args)

    if args.json:
        items = collect_cdz(session, cfg, date_from, date_to, workers=args.workers)
        payload: list[dict[str, Any]] = [asdict(item) for item in items]
        if args.progress:
            progress = load_cdz_progress_safe(
                session, cfg, items, args.workers
            )
            for entry, item in zip(payload, items):
                entry["progress"] = progress.get(
                    (item.homework_entry_id, item.material_uuid)
                )
        print(
            json.dumps(
                payload,
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print(
        f"Ищу ЦДЗ с {date_from.isoformat()} по {date_to.isoformat()}..."
    )
    items = collect_cdz(session, cfg, date_from, date_to, workers=args.workers)
    progress = None
    if args.progress and items:
        print("Загружаю баллы и статусы попыток...")
        progress = load_cdz_progress_safe(
            session, cfg, items, args.workers
        )
    print_cdz_list(items, progress)
    if items:
        print(
            "\nЗапустить прохождение:\n"
            "  python cdz.py solve\n"
            "или сразу выбранное:\n"
            f"  python cdz.py solve --index {items[0].index}"
        )
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    meta, attempt = load_attempt_file(args.file)
    if meta:
        print(f"Предмет: {meta.get('subject', '?')}")
        print(f"ЦДЗ: {meta.get('title', '?')}")
        print(f"Попытка: {attempt.get('challenge_attempt_id')}")
    tasks = all_tasks(attempt)
    for number, (_group, task) in enumerate(tasks, start=1):
        print_task(task, number, len(tasks))
    return 0


def cmd_solve(args: argparse.Namespace) -> int:
    cfg = load_config()
    session = make_session(cfg.token)
    task_numbers = parse_task_numbers(args.tasks)

    item: CdzItem | None = None
    challenge_id = ""
    save_path: Path | None = None
    meta: dict[str, Any] = {}
    attempt: dict[str, Any]
    auth: UchebnikSession | None = None
    already_answered: dict[str, Any] = {}

    if args.attempt_file:
        save_path = resolve_attempt_path(args.attempt_file)
        meta, attempt = load_attempt_file(save_path)
        ensure_task_numbers(task_numbers, len(all_tasks(attempt)))
        challenge_id = str(meta.get("challenge_id") or args.challenge_id or "")
        already_answered = (
            {} if args.reanswer else dict(meta.get("answers") or {})
        )
        if not challenge_id:
            print(
                "⚠ В файле нет challenge_id. Завершение попытки будет "
                "недоступно (укажи --challenge-id)."
            )
        print(
            "Продолжаю сохранённую попытку: "
            f"{attempt.get('challenge_attempt_id')}"
        )
    else:
        date_from, date_to = resolve_period(args)
        print(
            f"Ищу ЦДЗ с {date_from.isoformat()} по {date_to.isoformat()}..."
        )
        items = collect_cdz(
            session, cfg, date_from, date_to, workers=args.workers
        )
        print_cdz_list(items)

        if args.homework_id and args.material_id:
            item = find_item_by_ids(items, args.homework_id, args.material_id)
        elif args.index:
            item = choose_item(items, args.index)
        else:
            item = choose_item(items)

        print("\nВыбрано:")
        print(f"  Предмет: {item.subject}")
        print(f"  ЦДЗ:     {item.title}")
        print(f"  Дата:    {item.event_date}")
        if item.description:
            print(f"  ДЗ:      {item.description}")

        print("\nГотовлю запуск ЦДЗ...")
        player = resolve_player_url(session, cfg, item)
        challenge_id = str(player["challenge_id"])
        print(f"ЦДЗ id: {challenge_id}")

        auth = authenticate_uchebnik(session, cfg)
        info = get_challenge_info(session, auth, challenge_id)
        if info:
            print_challenge_attempt_info(info)
            if info.get("task_total_count"):
                ensure_task_numbers(
                    task_numbers, int(info["task_total_count"])
                )

        status, resumed_attempt, recovered = (
            resume_open_attempt_if_present(
                session, auth, challenge_id, player, info
            )
        )
        if status == "cancelled":
            print("Попытка оставлена открытой, ничего не отправлено.")
            return 0
        if resumed_attempt is not None:
            attempt = resumed_attempt
            save_path, saved_answers = save_attempt_with_recovered_answers(
                item, challenge_id, attempt, recovered
            )
            already_answered = (
                {} if args.reanswer else dict(saved_answers)
            )
            print(f"Попытка сохранена: {save_path.relative_to(ROOT)}")
        else:
            print("Начинаю новую попытку...")
            attempt = start_attempt(session, auth, challenge_id, player)
            recovered = extract_attempt_answers(attempt)
            if recovered:
                total = len(all_tasks(attempt))
                attempt_id = (
                    attempt.get("challenge_attempt_id")
                    or attempt.get("id")
                )
                started_at = str(
                    attempt.get("challenge_attempt_started_at") or ""
                )
                if not confirm_continue_open_attempt(
                    attempt_id, len(recovered), total, started_at
                ):
                    print(
                        "Попытка оставлена открытой, ничего не отправлено."
                    )
                    return 0
                print(
                    f"Продолжаю запущенную попытку #{attempt_id}: "
                    f"введено {format_answers_count(len(recovered))} "
                    f"из {total}."
                )
            save_path, saved_answers = save_attempt_with_recovered_answers(
                item, challenge_id, attempt, recovered
            )
            already_answered = (
                {} if args.reanswer else dict(saved_answers)
            )
            print(f"Попытка сохранена: {save_path.relative_to(ROOT)}")

    if auth is None:
        auth = authenticate_uchebnik(session, cfg)

    run_attempt(
        session,
        auth,
        attempt,
        challenge_id=challenge_id,
        save_path=save_path,
        already_answered=already_answered,
        dry_run=args.dry_run,
        complete_mode=args.complete,
        task_numbers=task_numbers,
        text_answers=args.text_answers,
        subject_hint=(
            item.subject if item else str(meta.get("subject") or "")
        ),
        title_hint=(
            item.title if item else str(meta.get("title") or "")
        ),
    )
    return 0


def cmd_auto(args: argparse.Namespace) -> int:
    if args.preview_oracle and args.dry_run:
        raise CdzError(
            "--preview-oracle нельзя использовать вместе с --dry-run."
        )
    if args.preview_oracle and args.no_platform:
        raise CdzError(
            "--preview-oracle нельзя использовать вместе с --no-platform."
        )
    if args.preview_oracle and args.preview_oracle_rounds < 1:
        raise CdzError(
            "Максимум раундов preview-oracle должен быть >= 1."
        )
    if args.preview_oracle and args.preview_oracle_max_requests < 1:
        raise CdzError(
            "Максимум запросов preview-oracle должен быть >= 1."
        )
    if args.preview_candidates and not args.preview_oracle:
        print(
            "⚠ --preview-candidates используется только с "
            "--preview-oracle — файл будет проигнорирован."
        )

    cfg = load_config()
    session = make_session(cfg.token)
    task_numbers = parse_task_numbers(args.tasks)

    item: CdzItem | None = None
    challenge_id = ""
    save_path: Path | None = None
    meta: dict[str, Any] = {}
    attempt: dict[str, Any] | None = None
    player: dict[str, Any] | None = None
    auth: UchebnikSession | None = None
    already_answered: dict[str, Any] = {}

    if args.attempt_file:
        save_path = resolve_attempt_path(args.attempt_file)
        meta, attempt = load_attempt_file(save_path)
        ensure_task_numbers(task_numbers, len(all_tasks(attempt)))
        challenge_id = str(meta.get("challenge_id") or args.challenge_id or "")
        already_answered = (
            {} if args.reanswer else dict(meta.get("answers") or {})
        )
        if not challenge_id:
            raise CdzError(
                "В файле попытки нет challenge_id. Укажи --challenge-id."
            )
        print(
            "Продолжаю сохранённую попытку: "
            f"{attempt.get('challenge_attempt_id')}"
        )
    else:
        date_from, date_to = resolve_period(args)
        print(
            f"Ищу ЦДЗ с {date_from.isoformat()} по {date_to.isoformat()}..."
        )
        items = collect_cdz(
            session, cfg, date_from, date_to, workers=args.workers
        )
        print_cdz_list(items)

        if args.homework_id and args.material_id:
            item = find_item_by_ids(items, args.homework_id, args.material_id)
        elif args.index:
            item = choose_item(items, args.index)
        else:
            item = choose_item(items)

        print("\nВыбрано:")
        print(f"  Предмет: {item.subject}")
        print(f"  ЦДЗ:     {item.title}")
        print(f"  Дата:    {item.event_date}")
        if item.description:
            print(f"  ДЗ:      {item.description}")

        print("\nГотовлю запуск ЦДЗ...")
        player = resolve_player_url(session, cfg, item)
        challenge_id = str(player["challenge_id"])
        print(f"ЦДЗ id: {challenge_id}")

        auth = authenticate_uchebnik(session, cfg)
        info = get_challenge_info(session, auth, challenge_id)
        if info:
            print_challenge_attempt_info(info)
            if info.get("task_total_count"):
                ensure_task_numbers(
                    task_numbers, int(info["task_total_count"])
                )

        status, resumed_attempt, recovered = (
            resume_open_attempt_if_present(
                session, auth, challenge_id, player, info
            )
        )
        if status == "cancelled":
            print("Попытка оставлена открытой, ничего не отправлено.")
            return 0
        if resumed_attempt is not None:
            attempt = resumed_attempt
            save_path, saved_answers = save_attempt_with_recovered_answers(
                item, challenge_id, attempt, recovered
            )
            already_answered = (
                {} if args.reanswer else dict(saved_answers)
            )
            print(f"Попытка сохранена: {save_path.relative_to(ROOT)}")

    if auth is None:
        auth = authenticate_uchebnik(session, cfg)

    if args.duration < 0:
        raise CdzError("--duration не может быть отрицательным.")
    if args.duration_jitter < 0:
        raise CdzError("--duration-jitter не может быть отрицательным.")

    run_auto(
        session,
        auth,
        challenge_id=challenge_id,
        attempt=attempt,
        item=item,
        player=player,
        save_path=save_path,
        already_answered=already_answered,
        source_attempt_id=args.source_attempt,
        answers_file=args.answers,
        dry_run=args.dry_run,
        complete_mode=args.complete,
        save_answers=not args.no_save_answers,
        platform=not args.no_platform,
        duration_minutes=args.duration,
        duration_jitter_minutes=args.duration_jitter,
        title_hint=(
            item.title if item else str(meta.get("title") or "")
        ),
        subject_hint=(
            item.subject if item else str(meta.get("subject") or "")
        ),
        task_numbers=task_numbers,
        text_answers=args.text_answers,
        preview_mode=args.preview_mode,
        preview_oracle=args.preview_oracle,
        preview_candidates_file=args.preview_candidates,
        preview_oracle_rounds=args.preview_oracle_rounds,
        preview_oracle_max_requests=args.preview_oracle_max_requests,
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Просмотр, ручное и автоматическое прохождение ЦДЗ МЭШ."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Примеры:\n"
            "  python cdz.py list --date 2026-12-10\n"
            "  python cdz.py solve\n"
            "  python cdz.py solve --index 3\n"
            "  python cdz.py solve --attempt-file attempts/attempt_....json\n"
            "  python cdz.py auto --date 2026-11-19 --index 1\n"
            "  python cdz.py auto --index 1 --tasks 2-4,7 --text-answers\n"
            "  python cdz.py auto --index 1 --source-attempt 423744210\n"
            "  python cdz.py auto --index 1 --duration 15 --duration-jitter 3\n"
            "  python cdz.py auto --index 1 --dry-run\n"
            "  python cdz.py auto --index 1 --preview-oracle --preview-mode default\n"
            "  python cdz.py show attempts/attempt_....json\n"
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    def add_period_args(subparser: argparse.ArgumentParser) -> None:
        subparser.add_argument(
            "--date",
            help="один день в формате YYYY-MM-DD",
        )
        subparser.add_argument(
            "--from",
            dest="date_from",
            help="начало периода YYYY-MM-DD (по умолчанию: сегодня - 14 дней)",
        )
        subparser.add_argument(
            "--to",
            dest="date_to",
            help="конец периода YYYY-MM-DD (по умолчанию: сегодня + 7 дней)",
        )
        subparser.add_argument(
            "--workers",
            type=int,
            default=12,
            help="сколько уроков запрашивать параллельно (по умолчанию 12)",
        )

    def add_logging_args(subparser: argparse.ArgumentParser) -> None:
        subparser.add_argument(
            "--log-level",
            type=str.upper,
            choices=("DEBUG", "INFO", "WARNING", "ERROR"),
            default="INFO",
            help="уровень записи в logs/cdz.log (по умолчанию INFO)",
        )
        subparser.add_argument(
            "--log-file",
            help="путь к файлу логов (по умолчанию logs/cdz.log)",
        )

    def add_text_answers_arg(subparser: argparse.ArgumentParser) -> None:
        subparser.add_argument(
            "--text-answers",
            "--answers-text",
            dest="text_answers",
            action="store_true",
            help=(
                "в итоговой сводке показывать текст вариантов вместо "
                "их номеров"
            ),
        )

    library_parser = subparsers.add_parser(
        "library", help="найти материалы в библиотеке МЭШ (например, ЦДЗ)"
    )
    add_logging_args(library_parser)
    library_parser.add_argument(
        "--grade", type=int, help="класс, например 10"
    )
    library_parser.add_argument(
        "--tag", help="тег материала, например цдз"
    )
    library_parser.add_argument(
        "--type",
        dest="alias",
        help="тип материала, например test_specification",
    )
    library_parser.add_argument("--search", help="поисковый запрос")
    library_parser.add_argument(
        "--page", type=int, default=1, help="номер страницы (с 1)"
    )
    library_parser.add_argument(
        "--per-page",
        type=int,
        default=20,
        dest="per_page",
        help="сколько материалов показать (по умолчанию 20)",
    )
    library_parser.set_defaults(func=cmd_library)

    list_parser = subparsers.add_parser(
        "list", help="показать список доступных ЦДЗ"
    )
    add_logging_args(list_parser)
    add_period_args(list_parser)
    list_parser.add_argument(
        "--json", action="store_true", help="вывести список в JSON"
    )
    list_parser.add_argument(
        "--progress",
        "--scores",
        action="store_true",
        dest="progress",
        help="показать баллы и статус попыток (решено/открыта)",
    )
    list_parser.set_defaults(func=cmd_list)

    solve_parser = subparsers.add_parser(
        "solve", help="запустить ЦДЗ и ввести ответы вручную"
    )
    add_logging_args(solve_parser)
    add_period_args(solve_parser)
    add_text_answers_arg(solve_parser)
    solve_parser.add_argument(
        "--index",
        type=int,
        help="номер ЦДЗ из списка list",
    )
    solve_parser.add_argument(
        "--tasks",
        "--task-range",
        dest="tasks",
        help=(
            "выполнять только задания из диапазона: 1-5, 3, 2-4,7,9-10 "
            "(нумерация с 1)"
        ),
    )
    solve_parser.add_argument(
        "--homework-id",
        type=int,
        help="homework_entry_id выбранного ЦДЗ",
    )
    solve_parser.add_argument(
        "--material-id",
        help="uuid материала выбранного ЦДЗ",
    )
    solve_parser.add_argument(
        "--attempt-file",
        help="продолжить сохранённую попытку вместо запуска новой",
    )
    solve_parser.add_argument(
        "--challenge-id",
        help="id ЦДЗ (нужен только для --attempt-file без challenge_id в файле)",
    )
    solve_parser.add_argument(
        "--reanswer",
        action="store_true",
        help="не пропускать задания, ответы на которые уже были отправлены",
    )
    solve_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="показать ответы, но не отправлять их",
    )
    solve_parser.add_argument(
        "--complete",
        choices=("ask", "yes", "no"),
        default="ask",
        help="завершать ли попытку после ответов (по умолчанию спросить)",
    )
    solve_parser.set_defaults(func=cmd_solve)

    auto_parser = subparsers.add_parser(
        "auto",
        aliases=["autosolve"],
        help="пройти ЦДЗ автоматически по известным правильным ответам",
    )
    add_logging_args(auto_parser)
    add_period_args(auto_parser)
    add_text_answers_arg(auto_parser)
    auto_parser.add_argument(
        "--index",
        type=int,
        help="номер ЦДЗ из списка list",
    )
    auto_parser.add_argument(
        "--tasks",
        "--task-range",
        dest="tasks",
        help=(
            "выполнять только задания из диапазона: 1-5, 3, 2-4,7,9-10 "
            "(нумерация с 1)"
        ),
    )
    auto_parser.add_argument(
        "--homework-id",
        type=int,
        help="homework_entry_id выбранного ЦДЗ",
    )
    auto_parser.add_argument(
        "--material-id",
        help="uuid материала выбранного ЦДЗ",
    )
    auto_parser.add_argument(
        "--attempt-file",
        help="продолжить сохранённую попытку вместо запуска новой",
    )
    auto_parser.add_argument(
        "--challenge-id",
        help="id ЦДЗ (нужен только для --attempt-file без challenge_id в файле)",
    )
    auto_parser.add_argument(
        "--source-attempt",
        type=int,
        help="id завершённой попытки, из которой брать правильные ответы",
    )
    auto_parser.add_argument(
        "--answers",
        help="дополнительный JSON-файл с ответами по task_id",
    )
    auto_parser.add_argument(
        "--reanswer",
        action="store_true",
        help="не пропускать задания, ответы на которые уже были отправлены",
    )
    auto_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="подобрать ответы и показать их, но ничего не отправлять",
    )
    auto_parser.add_argument(
        "--complete",
        choices=("auto", "ask", "yes", "no"),
        default="auto",
        help=(
            "завершать ли попытку: auto — только если решены все задания "
            "(по умолчанию), ask — спросить, yes/no — всегда/никогда"
        ),
    )
    auto_parser.add_argument(
        "--no-save-answers",
        dest="no_save_answers",
        action="store_true",
        help="не пополнять банк ответов answers/task_answers.json",
    )
    auto_parser.add_argument(
        "--no-platform",
        dest="no_platform",
        action="store_true",
        help="не искать ответы через preview-режим библиотеки МЭШ",
    )
    auto_parser.add_argument(
        "--preview-mode",
        choices=PREVIEW_MODES,
        default=PREVIEW_MODE,
        help=(
            "режим preview-страницы: preview_olympiad (по умолчанию) "
            "или default"
        ),
    )
    auto_parser.add_argument(
        "--preview-oracle",
        dest="preview_oracle",
        action="store_true",
        help=(
            "проверять кандидатов ответов в отдельных preview-попытках "
            "и принимать только подтверждённые сервером"
        ),
    )
    auto_parser.add_argument(
        "--preview-candidates",
        metavar="FILE",
        help=(
            "JSON с кандидатами ответов по task_id для preview-oracle "
            "(строки, числа и составные типы)"
        ),
    )
    auto_parser.add_argument(
        "--preview-rounds",
        dest="preview_oracle_rounds",
        type=int,
        default=PREVIEW_ORACLE_MAX_ROUNDS,
        help=(
            "максимум раундов preview-oracle "
            f"(по умолчанию {PREVIEW_ORACLE_MAX_ROUNDS})"
        ),
    )
    auto_parser.add_argument(
        "--preview-max-requests",
        dest="preview_oracle_max_requests",
        type=int,
        default=PREVIEW_ORACLE_MAX_REQUESTS,
        help=(
            "максимум API-запросов preview-oracle "
            f"(по умолчанию {PREVIEW_ORACLE_MAX_REQUESTS})"
        ),
    )
    auto_parser.add_argument(
        "--duration",
        type=float,
        default=0.0,
        help=(
            "желаемое время решения ЦДЗ в минутах (0 — без пауз, "
            "по умолчанию 0)"
        ),
    )
    auto_parser.add_argument(
        "--duration-jitter",
        type=float,
        default=0.0,
        help=(
            "случайное отклонение времени решения ± в минутах "
            "(по умолчанию 0)"
        ),
    )
    auto_parser.set_defaults(func=cmd_auto)

    show_parser = subparsers.add_parser(
        "show", help="показать задания из сохранённой попытки"
    )
    add_logging_args(show_parser)
    show_parser.add_argument("file", help="путь к JSON попытки")
    show_parser.set_defaults(func=cmd_show)

    return parser


def main() -> int:
    configure_console()
    parser = build_parser()
    args = parser.parse_args()
    setup_logging(
        getattr(args, "log_level", "INFO"),
        getattr(args, "log_file", None),
    )
    logger.info("Запуск команды: %s", args.command)
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        logger.warning("Остановлено пользователем")
        print("\nВыход.")
        return 130
    except CdzError as exc:
        logger.error("Ошибка: %s", exc)
        print(f"\nОшибка: {exc}", file=sys.stderr)
        return 1
    except requests.RequestException as exc:
        logger.error("Сетевая ошибка: %s", exc)
        print(f"\nСетевая ошибка: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
