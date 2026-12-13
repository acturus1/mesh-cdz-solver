#!/usr/bin/env python3
"""
ЦДЗ МЭШ — интерактивный помощник.

Что умеет:
  * показывает список цифровых домашних заданий (ЦДЗ) из дневника МЭШ;
  * запускает выбранное ЦДЗ и получает все задания;
  * показывает задания, варианты ответа и картинки;
  * даёт ввести ответ вручную и сразу отправляет его в ЦДЗ;
  * автоматически проходит ЦДЗ по своим завершённым попыткам и банку ответов;
  * решает новые задания через LLM (Cloudflare Workers AI и др.);
  * по желанию завершает попытку.

Примеры:
  python cdz.py list
  python cdz.py list --date 2026-12-10
  python cdz.py solve
  python cdz.py solve --index 3
  python cdz.py solve --homework-id 360050255 --material-id 5e6dfa8a-93c6-5fec-bc80-b2919109cb59
  python cdz.py show attempts/attempt_....json
  python cdz.py solve --attempt-file attempts/attempt_....json
  python cdz.py auto --date 2026-11-19 --index 1 --solver llm
  python cdz.py auto --date 2026-11-19 --index 1 --duration 15 --duration-jitter 3

Данные для авторизации берутся из .env:
  MESH_TOKEN      — токен дневника school.mos.ru (Bearer ...)
  PROFILE_ID      — id профиля ученика (число)
  PERSON_ID       — guid ученика (необязательно, можно достать из токена)
  LLM_API_KEY     — API-токен LLM (необязательно)
  LLM_ACCOUNT_ID  — id аккаунта Cloudflare Workers AI (необязательно)
  LLM_BASE_URL    — OpenAI-совместимый endpoint LLM
  LLM_MODEL       — модель LLM (по умолчанию Qwen3.8 27B в Cloudflare)
  LLM_MAX_TOKENS  — лимит токенов ответа (для reasoning-моделей 6000+)
  LLM_IMAGES      — 0, чтобы не отправлять изображения (для текстовых моделей)
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import random
import re
import sys
import time
import uuid
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

DIARY_BASE = "https://school.mos.ru"
UCHEBNIK_BASE = "https://uchebnik.mos.ru"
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


class CdzError(Exception):
    pass


class LlmQuotaExceeded(CdzError):
    pass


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


def jwt_payload(token: str) -> dict[str, Any]:
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        return json.loads(base64.urlsafe_b64decode(part))
    except Exception:
        return {}


@dataclass
class Config:
    token: str
    profile_id: str
    person_id: str


CLOUDFLARE_LLM_BASE_URL = (
    "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1"
)
CLOUDFLARE_LLM_MODEL = "@cf/qwen/qwen3.8-27b"

DEFAULT_LLM_BASE_URL = CLOUDFLARE_LLM_BASE_URL
DEFAULT_LLM_MODEL = CLOUDFLARE_LLM_MODEL


@dataclass
class LlmConfig:
    api_key: str
    base_url: str
    model: str
    timeout: int = 120
    max_tokens: int = 6000
    send_images: bool = True
    reasoning_effort: str | None = None


def load_config() -> Config:
    token = get_env("MESH_TOKEN") or get_env("MESH_JWT_TOKEN")
    if not token:
        raise CdzError(
            "В .env не найден MESH_TOKEN.\n"
            "Открой school.mos.ru, F12 -> Network -> любой запрос к API -> "
            "скопируй заголовок Authorization (без слова Bearer)."
        )

    payload = jwt_payload(token)
    exp = payload.get("exp")
    if exp and int(exp) <= int(datetime.now().timestamp()) + 30:
        raise CdzError(
            "Токен MESH_TOKEN истёк. Получи новый токен на school.mos.ru "
            "(F12 -> Network -> Authorization) и обнови .env."
        )

    profile_id = get_env("PROFILE_ID") or get_env("MESH_STUDENT_ID")
    if not profile_id:
        raise CdzError("В .env не найден PROFILE_ID (id профиля ученика).")

    person_id = get_env("PERSON_ID")
    if not person_id:
        person_id = payload.get("msh")
    if not person_id:
        raise CdzError(
            "В .env не найден PERSON_ID, и его не удалось достать из токена."
        )

    return Config(token=token, profile_id=str(profile_id), person_id=str(person_id))


def load_llm_config(
    *,
    model: str | None = None,
    base_url: str | None = None,
    send_images: bool | None = None,
) -> LlmConfig | None:
    """Загрузить настройки OpenAI-совместимого LLM API.

    По умолчанию используется Cloudflare Workers AI (LLM_ACCOUNT_ID +
    LLM_API_KEY). Любой другой OpenAI-совместимый endpoint подключается
    через LLM_BASE_URL.
    """
    api_key = (
        get_env("LLM_API_KEY")
        or get_env("CLOUDFLARE_API_TOKEN")
        or get_env("GEMINI_API_KEY")
        or get_env("GOOGLE_API_KEY")
    )
    if not api_key:
        return None

    account_id = (
        get_env("LLM_ACCOUNT_ID") or get_env("CLOUDFLARE_ACCOUNT_ID")
    )
    resolved_base = base_url or get_env("LLM_BASE_URL")
    if not resolved_base and account_id:
        resolved_base = CLOUDFLARE_LLM_BASE_URL.format(
            account_id=account_id
        )
    resolved_base = resolved_base or DEFAULT_LLM_BASE_URL
    if "{account_id}" in resolved_base:
        if not account_id:
            raise CdzError(
                "В LLM_BASE_URL указан {account_id}, но LLM_ACCOUNT_ID "
                "не заполнен. Добавь id аккаунта Cloudflare в .env."
            )
        resolved_base = resolved_base.replace("{account_id}", account_id)
    resolved_base = resolved_base.rstrip("/")

    resolved_model = model or get_env("LLM_MODEL")
    if not resolved_model:
        if "api.cloudflare.com" in resolved_base:
            resolved_model = CLOUDFLARE_LLM_MODEL
        else:
            resolved_model = DEFAULT_LLM_MODEL

    timeout_raw = get_env("LLM_TIMEOUT", "120")
    try:
        timeout = max(10, int(timeout_raw))
    except (TypeError, ValueError):
        timeout = 120

    max_tokens_raw = get_env("LLM_MAX_TOKENS", "6000")
    try:
        max_tokens = max(256, int(max_tokens_raw))
    except (TypeError, ValueError):
        max_tokens = 6000

    if send_images is None:
        images_raw = (get_env("LLM_IMAGES", "1") or "1").lower()
        send_images = images_raw not in ("0", "false", "no", "off")

    return LlmConfig(
        api_key=api_key,
        base_url=resolved_base,
        model=resolved_model,
        timeout=timeout,
        max_tokens=max_tokens,
        send_images=send_images,
        reasoning_effort=get_env("LLM_REASONING_EFFORT"),
    )


# ---------------------------------------------------------------------------
# HTTP-клиенты дневника и библиотеки
# ---------------------------------------------------------------------------


def make_session(token: str) -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    session.cookies.set("auth_token", token, domain=".mos.ru", path="/")
    session.cookies.set("aupd_token", token, domain=".mos.ru", path="/")
    print(f"[debug] Сессия создана. Куки: {len(session.cookies)} шт.")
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
    events = fetch_events(session, cfg, date_from, date_to)
    if not events:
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
    return result


def print_cdz_list(items: Iterable[CdzItem]) -> None:
    print(f"\n{'№':>3}  {'Дата':<10}  {'Предмет':<34}  ЦДЗ")
    print("-" * 100)
    found = False
    for item in items:
        found = True
        subject = item.subject if len(item.subject) <= 34 else item.subject[:33] + "…"
        print(f"{item.index:>3}  {item.event_date:<10}  {subject:<34}  {item.title}")
    if not found:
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
    print(f"[debug] OAuth: запрос к {auth_url[:80]}...")

    resp = session.get(auth_url, timeout=30)
    print(f"[debug] OAuth: статус {resp.status_code}, редиректов {len(resp.history)}")
    check_response(resp, "Ошибка OAuth-авторизации в библиотеке МЭШ")

    code = None
    candidates = [resp.url or ""] + [h.headers.get("Location", "") for h in resp.history]
    candidates.append(resp.text or "")
    for candidate in candidates:
        match = re.search(r"code=([a-f0-9-]+)", urllib.parse.unquote(candidate))
        if match:
            code = match.group(1)
            print(f"[debug] OAuth: найден code={code[:8]}...")
            break

    if not code:
        print("[debug] OAuth: code не найден. Вот что было:")
        print(f"[debug]   Итоговый URL: {resp.url}")
        for h in resp.history:
            print(f"[debug]   Redirect: {h.status_code} -> {h.headers.get('Location', '')[:100]}")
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


def get_challenge_info(
    session: requests.Session, auth: UchebnikSession, challenge_id: str
) -> dict[str, Any] | None:
    url = f"{UCHEBNIK_BASE}/webtests/exam/rest/secure/challenge/{challenge_id}/info"
    print(f"[debug] info: GET {url}")
    resp = session.get(url, headers=test_headers(auth), timeout=30)
    print(f"[debug] info: статус {resp.status_code}")
    if not resp.ok:
        print(f"[debug] info: ответ {resp.text[:200]}")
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

    print(f"[debug] start-attempt: challenge_id={challenge_id}")
    print(f"[debug] start-attempt: actor={str(body.get('actorParam', ''))[:80]}")
    print(f"[debug] start-attempt: registration={str(body.get('registrationParam', ''))[:80]}")
    print(f"[debug] start-attempt: context={str(body.get('context', ''))[:80]}")
    print(f"[debug] start-attempt: activityId={str(body.get('activityIdParam', ''))[:80]}")

    url = f"{UCHEBNIK_BASE}/webtests/exam/rest/secure/challenge/{challenge_id}/start-attempt"
    print(f"[debug] start-attempt: POST {url}")

    resp = session.post(
        url,
        headers=test_headers(auth),
        json=body,
        timeout=30,
    )

    print(f"[debug] start-attempt: статус {resp.status_code}")
    
    if not resp.ok:
        print(f"[debug] start-attempt: тело ошибки {resp.text[:500]}")

    check_response(resp, "Не удалось начать попытку прохождения ЦДЗ")
    
    data = resp.json()
    attempt_id = data.get("challenge_attempt_id") or data.get("id")
    print(f"[debug] start-attempt: attempt_id={attempt_id}")
    
    if not attempt_id:
        print(f"[debug] start-attempt: ответ сервера {json.dumps(data, ensure_ascii=False)[:500]}")
        raise CdzError(
            "Сервер не вернул id попытки:\n"
            + json.dumps(data, ensure_ascii=False)[:500]
        )
    
    data.setdefault("challenge_attempt_id", attempt_id)
    return data


def complete_attempt(
    session: requests.Session,
    auth: UchebnikSession,
    challenge_id: str,
) -> dict[str, Any] | None:
    resp = session.post(
        f"{UCHEBNIK_BASE}/webtests/exam/rest/secure/challenge/"
        f"{challenge_id}/complete_attempt",
        headers={**test_headers(auth), "Content-Type": "application/json"},
        json={"challenge_id": challenge_id},
        timeout=30,
    )
    if not resp.ok:
        print(f"⚠ Не удалось завершить попытку: HTTP {resp.status_code}")
        print((resp.text or "")[:1000])
        return None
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
    resp = session.get(url, headers=test_headers(auth), timeout=30)
    if allow_forbidden and resp.status_code == 403:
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


def fetch_my_attempts(
    session: requests.Session,
    auth: UchebnikSession,
    challenge_id: str,
) -> tuple[list[dict[str, Any]], int | None]:
    assignment = fetch_my_assignment(session, auth, challenge_id)
    if not assignment:
        return [], None
    context_id = assignment.get("assignment_context_id")
    if not context_id:
        return [], None

    data = api_get_json(
        session,
        auth,
        CONTEXT_RESULT_URL.format(context_id=context_id),
        "Не удалось получить историю попыток ЦДЗ",
    )
    if not data:
        return [], int(context_id)

    for user_result in data.get("user_results") or []:
        if str(user_result.get("assignment_context_id")) != str(context_id):
            continue
        attempts = user_result.get("attempts") or []
        return [a for a in attempts if isinstance(a, dict)], int(context_id)
    return [], int(context_id)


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


def create_preview_challenge(
    session: requests.Session,
    auth: UchebnikSession,
    spec_id: Any,
) -> str | None:
    """Создать preview-чемпионат по спецификации и вернуть его id."""
    resp = session.get(
        PREVIEW_URL.format(spec_id=spec_id),
        headers=test_headers(auth),
        params={"mode": PREVIEW_MODE},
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
    return match.group(1)


def start_preview_attempt(
    session: requests.Session,
    auth: UchebnikSession,
    preview_id: str,
) -> dict[str, Any]:
    """Запустить preview-попытку без данных лаунчера."""
    player = {
        "actor": "",
        "registration": "",
        "activityId": f"{UCHEBNIK_BASE}/exam/challenge/{preview_id}",
        "context": "",
    }
    return start_attempt(session, auth, preview_id, player)


def extract_preview_answers(
    result: dict[str, Any] | None,
    tasks_by_id: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Достать correct_answer из результата preview-попытки."""
    if not result:
        return {}

    answers: dict[str, dict[str, Any]] = {}
    for group in result.get("results") or []:
        for task in group.get("challenge_tasks") or []:
            task_id = str(task.get("id") or "")
            real_task = tasks_by_id.get(task_id)
            if not real_task:
                continue

            feedback = task.get("answer_feedback") or {}
            correct = feedback.get("correct_answer")
            if not isinstance(correct, dict) or not correct:
                continue

            payload = dict(correct)
            payload.setdefault("@answer_type", answer_type(real_task))
            ok, reason = validate_answer_payload(real_task, payload)
            if not ok:
                print(
                    f"⚠ Preview-ответ для задания {task_id} не подходит: "
                    f"{reason}."
                )
                continue
            answers[task_id] = payload
    return answers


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
) -> dict[str, dict[str, Any]]:
    """Найти ответы через preview-режим спецификации из библиотеки.

    Возвращает пустой словарь, если спецификация не найдена, не совпала
    по набору заданий или preview не отдал правильные ответы.
    """
    tasks_by_id = {
        str(task.get("id")): task for _group, task in tasks
    }
    if not tasks_by_id:
        return {}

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
    for candidate in candidates[:max_specs]:
        spec_id = str(candidate.get("id") or "")
        if not spec_id:
            continue
        name = candidate.get("name") or candidate.get("title") or ""
        print(f"\n→ Проверяю спецификацию {spec_id}: {name}")

        preview_id = create_preview_challenge(session, auth, spec_id)
        if not preview_id:
            continue

        try:
            preview_attempt = start_preview_attempt(
                session, auth, preview_id
            )
        except CdzError as exc:
            print(f"⚠ Не удалось запустить preview: {exc}")
            continue

        preview_tasks = all_tasks(preview_attempt)
        preview_ids = {
            str(task.get("id")) for _group, task in preview_tasks
        }
        complete_attempt(session, auth, preview_id)

        if preview_ids != real_ids:
            missing = len(real_ids - preview_ids)
            extra = len(preview_ids - real_ids)
            print(
                "⚠ Набор заданий не совпал: "
                f"нет {missing}, лишних {extra} — пропускаю."
            )
            continue

        result = fetch_attempt_result(
            session,
            auth,
            preview_id,
            preview_attempt.get("challenge_attempt_id")
            or preview_attempt.get("id"),
        )
        answers = extract_preview_answers(result, tasks_by_id)
        if not answers:
            print("⚠ Preview не отдал правильные ответы — пропускаю.")
            continue

        print(
            f"✓ Спецификация {spec_id} совпала: "
            f"ответов {len(answers)} из {len(real_ids)}."
        )
        return answers

    print("⚠ Подходящая спецификация с теми же заданиями не найдена.")
    return {}


def _is_task_correct(task: dict[str, Any]) -> bool:
    feedback = task.get("answer_feedback") or {}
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
    for group in result.get("results") or []:
        for task in group.get("challenge_tasks") or []:
            task_id = task.get("id")
            user_answer = task.get("user_answer")
            if not task_id or not isinstance(user_answer, dict):
                continue

            if not _is_task_correct(task):
                continue

            payload = dict(user_answer)
            payload.setdefault(
                "@answer_type",
                (task.get("answer") or {}).get("type"),
            )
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
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "_meta": {
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        },
        "answers": answers,
    }
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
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
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "_meta": {
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        },
        "wrong": wrong,
    }
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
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


def save_attempt(
    item: CdzItem,
    challenge_id: str,
    attempt: dict[str, Any],
    answers: dict[str, Any] | None = None,
) -> Path:
    directory = ROOT / "attempts"
    directory.mkdir(exist_ok=True)
    attempt_id = attempt.get("challenge_attempt_id") or attempt.get("id")
    filename = (
        f"attempt_{item.event_date}_{safe_filename(item.subject)}_"
        f"{challenge_id}_{attempt_id}.json"
    )
    path = directory / filename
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
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return path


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
        path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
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
# LLM-решатель (OpenAI-совместимый API: Cloudflare, Gemini, DeepSeek, ...)
# ---------------------------------------------------------------------------

SUPPORTED_LLM_TYPES = {
    "answer/single",
    "answer/multiple",
    "answer/number",
    "answer/number/interval",
    "answer/string",
    "answer/string/multiple",
    "answer/order",
    "answer/match",
    "answer/groups",
}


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


def _option_number(
    task: dict[str, Any],
    option_id: Any,
    *,
    types: tuple[str, ...] | None = None,
    exclude_types: tuple[str, ...] | None = None,
) -> str:
    """Номер варианта в той же нумерации, что видит LLM в промпте."""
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
    for index, option in enumerate(subset, start=1):
        if str(option.get("id")) == str(option_id):
            return str(index)
    return str(option_id)


def render_answer_payload(
    task: dict[str, Any], payload: dict[str, Any]
) -> str:
    """Показать ответ в виде, понятном человеку и модели."""
    task_type = answer_type(task) or str(payload.get("@answer_type") or "")

    if task_type == "answer/single":
        return _option_number(task, payload.get("id"))

    if task_type == "answer/multiple":
        ids = payload.get("ids") or []
        return ", ".join(_option_number(task, value) for value in ids)

    if task_type == "answer/order":
        ids = payload.get("ids_order") or []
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
            source_number = _option_number(
                task, source_id, types=("match/source",)
            )
            target_numbers = [
                _option_number(task, value, types=("match/target",))
                for value in (target_ids or [])
            ]
            pairs.append(f"{source_number}-{'/'.join(target_numbers)}")
        return ", ".join(pairs)

    if task_type == "answer/groups":
        parts: list[str] = []
        for group in payload.get("groups") or []:
            if not isinstance(group, dict):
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
    task: dict[str, Any], payload: dict[str, Any]
) -> str:
    try:
        return render_answer_payload(task, payload)
    except Exception:
        return json.dumps(payload, ensure_ascii=False)


def print_first_task_summary(
    tasks: list[tuple[dict[str, Any], dict[str, Any]]],
    answers: dict[str, dict[str, Any]] | None = None,
    extra_answers: dict[str, dict[str, Any]] | None = None,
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
            + _safe_render_answer(first_task, first_payload)
        )
    else:
        print("\nОтвет на первый вопрос: неизвестен.")

    print("\nОтветы по всем заданиям ЦДЗ:")
    for number, (_group, task) in enumerate(tasks, start=1):
        task_id = str(task.get("id"))
        payload = answer_map.get(task_id)
        if payload:
            answer_text = _safe_render_answer(task, payload)
        else:
            answer_text = "неизвестен"
        print(f"  {number}. [id {task_id}] {answer_text}")


def extract_json_object(text: str) -> dict[str, Any]:
    """Достать JSON-объект ответа модели, даже если есть ```json.

    Если модель нарассуждала несколько JSON-объектов, выбираем последний
    с полем ``answer``: именно он обычно является итоговым ответом.
    """
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)

    decoder = json.JSONDecoder()
    found: list[dict[str, Any]] = []
    for index, char in enumerate(cleaned):
        if char != "{":
            continue
        try:
            value, _end = decoder.raw_decode(cleaned[index:])
        except ValueError:
            continue
        if isinstance(value, dict):
            found.append(value)
    for value in reversed(found):
        if "answer" in value:
            return value
    if found:
        return found[0]
    raise CdzError("LLM не вернула JSON-объект.")


def llm_chat(
    config: LlmConfig,
    messages: list[dict[str, Any]],
    *,
    max_tokens: int = 6000,
    temperature: float = 0.2,
    debug: bool = False,
) -> str:
    url = f"{config.base_url}/chat/completions"
    headers = {
        "Authorization": f"Bearer {config.api_key}",
        "Content-Type": "application/json",
    }
    body = {
        "model": config.model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if config.reasoning_effort:
        body["reasoning_effort"] = config.reasoning_effort

    last_error = ""
    for attempt in range(1, 4):
        try:
            response = requests.post(
                url, headers=headers, json=body, timeout=config.timeout
            )
        except requests.RequestException as exc:
            last_error = str(exc)
            if attempt == 3:
                break
            delay = 2**attempt
            print(f"⏳ LLM: сетевая ошибка, повтор через {delay} с...")
            time.sleep(delay)
            continue

        if response.status_code == 429:
            text = response.text or ""
            if "daily free allocation" in text or "used up" in text:
                raise LlmQuotaExceeded(
                    "LLM: дневная бесплатная квота Cloudflare исчерпана. "
                    "Подожди сброса квоты (00:00 UTC) или подключи другого "
                    "OpenAI-совместимого провайдера через LLM_BASE_URL."
                )
        if response.status_code in (429, 500, 502, 503, 504):
            last_error = f"HTTP {response.status_code}: {response.text[:300]}"
            if attempt == 3:
                break
            retry_after = response.headers.get("Retry-After")
            try:
                delay = float(retry_after) if retry_after else float(2**attempt)
            except ValueError:
                delay = float(2**attempt)
            delay = min(delay, 30.0)
            print(
                f"⏳ LLM временно недоступна (HTTP {response.status_code}), "
                f"повтор через {delay:.0f} с..."
            )
            time.sleep(delay)
            continue

        if response.status_code in (401, 403):
            raise CdzError(
                "LLM отклонила API-ключ "
                f"(HTTP {response.status_code}). Проверь LLM_API_KEY в .env.\n"
                f"{response.text[:500]}"
            )
        if (
            response.status_code == 400
            and "max_tokens" in response.text
            and "max_completion_tokens" in response.text
        ):
            body.pop("max_tokens", None)
            body["max_completion_tokens"] = max_tokens
            print("⏳ LLM: повторяю запрос с max_completion_tokens...")
            continue
        if not response.ok:
            raise CdzError(
                f"LLM API: HTTP {response.status_code}\n{response.text[:1000]}"
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise CdzError("LLM API вернула не JSON.") from exc

        if debug:
            print("\n[LLM raw]", json.dumps(data, ensure_ascii=False)[:3000])

        if data.get("success") is False:
            errors = data.get("errors") or data.get("messages") or []
            raise CdzError(f"LLM API вернула ошибку: {errors}")

        choices = data.get("choices") or []
        if not choices:
            raise CdzError("LLM API вернула пустой ответ.")
        choice = choices[0]
        message = choice.get("message") or {}
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(
                str(part.get("text") or "")
                for part in content
                if isinstance(part, dict)
            )
        if not isinstance(content, str) or not content.strip():
            # Некоторые reasoning-модели при исчерпании max_tokens
            # оставляют пустой content, но кладут ответ в reasoning.
            reasoning = message.get("reasoning")
            if isinstance(reasoning, str) and reasoning.strip():
                content = reasoning
        if not isinstance(content, str) or not content.strip():
            finish_reason = choice.get("finish_reason") or "unknown"
            usage = data.get("usage") or {}
            raise CdzError(
                "LLM API вернула пустой текст ответа "
                f"(finish_reason={finish_reason}, usage={usage}). "
                "Увеличь LLM_MAX_TOKENS или LLM_TIMEOUT."
            )
        return content.strip()

    raise CdzError(f"LLM API недоступна: {last_error}")


def _llm_options_block(task: dict[str, Any]) -> str:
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
                lines.append(
                    f"{index}. {option.get('text') or option_content(option)}"
                )
            lines.append("Цели (справа):")
            for index, option in enumerate(targets, start=1):
                lines.append(
                    f"{index}. {option.get('text') or option_content(option)}"
                )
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
                lines.append(
                    f"{index}. {option.get('text') or option_content(option)}"
                )
            lines.append("Элементы:")
            for index, option in enumerate(items, start=1):
                lines.append(
                    f"{index}. {option.get('text') or option_content(option)}"
                )
            return "\n".join(lines)

    lines = ["Варианты ответа:"]
    for index, option in enumerate(options, start=1):
        text = str(option.get("text") or "").strip()
        content = option_content(option)
        if content and content != text:
            text = (text + " " + content).strip()
        lines.append(f"{index}. {text or '(без текста)'}")
    return "\n".join(lines)


def build_llm_prompt(
    task: dict[str, Any],
    *,
    subject: str = "",
    title: str = "",
    wrong_answers: list[dict[str, Any]] | None = None,
) -> str:
    task_type = answer_type(task)
    parts: list[str] = []
    if subject:
        parts.append(f"Предмет: {subject}")
    if title:
        parts.append(f"ЦДЗ: {title}")
    parts.append("Задание:\n" + format_question(task))

    options_block = _llm_options_block(task)
    if options_block:
        parts.append(options_block)

    if wrong_answers:
        lines = [
            "Ранее на это задание уже отправлялись ответы, и сервер "
            "признал их неверными:"
        ]
        for record in wrong_answers:
            answer = record.get("answer") if isinstance(record, dict) else None
            if not isinstance(answer, dict) or not answer:
                continue
            lines.append(f"- {render_answer_payload(task, answer)}")
        if len(lines) > 1:
            lines.append(
                "Не повторяй эти ответы. Перепроверь решение и предложи "
                "другой ответ."
            )
            parts.append("\n".join(lines))

    instruction = TYPE_INSTRUCTIONS.get(task_type, "")
    if task_type == "answer/number":
        instruction = (
            "Верни только число без единиц измерения и пояснений. "
            "Если чисел несколько — раздели их точкой с запятой."
        )
    elif task_type == "answer/single":
        instruction = "Верни номер одного варианта из списка."
    elif task_type == "answer/multiple":
        instruction = "Верни номера всех подходящих вариантов через запятую."
    elif task_type == "answer/order":
        instruction = (
            "Верни номера всех вариантов в правильном порядке через пробел."
        )
    elif task_type == "answer/match":
        instruction = (
            "Верни пары «номер источника-номер цели», например: 1-3, 2-1."
        )
    elif task_type == "answer/groups":
        instruction = (
            "Верни пары «номер элемента-номер группы», например: 1-2, 3-1."
        )
    elif task_type == "answer/string":
        instruction = (
            "Верни текст ответа. Если полей несколько — раздели их через |||."
        )
    elif task_type == "answer/string/multiple":
        instruction = (
            "Верни ответы по порядку, разделяя их через |||."
        )

    if instruction:
        parts.append("Формат ответа: " + instruction)

    parts.append(
        "Реши задание самостоятельно. Если не уверен, поставь низкую "
        "confidence, но не выдумывай."
    )
    return "\n\n".join(parts)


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
    path.write_text(text + "\n", encoding="utf-8")
    return path


def _extract_json_mapping(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)

    decoder = json.JSONDecoder()
    found: list[dict[str, Any]] = []
    for index, char in enumerate(cleaned):
        if char != "{":
            continue
        try:
            value, _end = decoder.raw_decode(cleaned[index:])
        except ValueError:
            continue
        if isinstance(value, dict):
            found.append(value)

    if not found:
        raise ValueError("JSON-объект не найден.")

    for value in reversed(found):
        if isinstance(value.get("answers"), dict):
            return value

    task_like = [
        value
        for value in found
        if value and all(str(key).isdigit() for key in value)
    ]
    if task_like:
        merged: dict[str, Any] = {}
        for value in task_like:
            merged.update(value)
        return merged
    return found[-1]


def parse_external_answers(
    raw: str,
    tasks_by_id: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Разобрать и проверить JSON, полученный от внешней нейросети."""
    raw = raw.strip()
    if not raw:
        return {}

    candidate = Path(raw).expanduser()
    if not raw.startswith("{") and candidate.exists():
        text = candidate.read_text(encoding="utf-8")
    else:
        text = raw

    data = _extract_json_mapping(text)
    if isinstance(data.get("answers"), dict):
        data = data["answers"]

    answers: dict[str, dict[str, Any]] = {}
    for key, value in data.items():
        task_id = str(key)
        task = tasks_by_id.get(task_id)
        if not task or value is None:
            continue

        if isinstance(value, dict):
            if (
                "@answer_type" not in value
                and isinstance(value.get("answer"), dict)
            ):
                value = value["answer"]
            payload = dict(value)
            payload.setdefault("@answer_type", answer_type(task))
        elif isinstance(value, list):
            if answer_type(task) == "answer/number":
                raw_value = ";".join(str(item) for item in value)
            else:
                raw_value = " ".join(str(item) for item in value)
            payload = build_answer(task, raw_value)
        else:
            payload = build_answer(task, str(value))

        if not payload:
            continue
        ok, reason = validate_answer_payload(task, payload)
        if not ok:
            print(f"⚠ Задание {task_id}: {reason} — ответ пропущен.")
            continue
        answers[task_id] = payload
    return answers


def ask_external_answers(
    tasks: list[dict[str, Any]],
    *,
    challenge_id: str,
    subject: str = "",
    title: str = "",
    wrong_answers: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Показать промт, принять JSON от пользователя и проверить ответы."""
    prompt = build_external_prompt(
        tasks,
        subject=subject,
        title=title,
        wrong_answers=wrong_answers,
    )
    path = save_external_prompt(prompt, challenge_id)
    print(f"\nПромт для внешней нейросети сохранён: {path.relative_to(ROOT)}")

    if not sys.stdin.isatty():
        print(
            "Нет интерактивной консоли: получи ответ нейросети, сохрани "
            "его в JSON и запусти снова с --answers <файл>."
        )
        return {}

    print("\n" + "=" * 80)
    print(prompt)
    print("=" * 80)
    print(
        "Вставь JSON-ответ одной строкой или укажи путь к файлу. "
        "Enter — пропустить."
    )
    try:
        raw = input("Ответ: ").strip()
    except EOFError:
        print("\nНет ввода — ответы не загружены.")
        return {}
    if not raw:
        return {}
    try:
        answers = parse_external_answers(raw, {
            str(task.get("id")): task for task in tasks
        })
    except (OSError, ValueError) as exc:
        print(f"⚠ Не удалось разобрать ответ: {exc}")
        return {}
    print(f"✓ Принято ответов: {len(answers)} из {len(tasks)}.")
    return answers


def choose_unknown_action(
    *,
    on_unknown: str,
    llm_available: bool,
    remaining: int,
) -> str:
    """Выбрать, что делать с заданиями без готового ответа."""
    if on_unknown == "llm":
        if not llm_available:
            raise CdzError(
                "Для --on-unknown llm нужна настроенная LLM "
                "(LLM_API_KEY в .env)."
            )
        return "llm"
    if on_unknown in ("prompt", "skip"):
        return on_unknown

    if not sys.stdin.isatty():
        action = "llm" if llm_available else "prompt"
        print(
            f"\nНет интерактивной консоли — для {remaining} заданий "
            f"выбираю {action}."
        )
        return action

    print(
        f"\nБез готового ответа осталось заданий: {remaining}."
    )
    while True:
        print("Что делать с ними?")
        if llm_available:
            print("  1 — решить через LLM")
        else:
            print("  1 — LLM не настроена")
        print("  2 — выдать промт для внешней нейросети")
        print("  3 — пропустить и оставить попытку открытой")
        raw = input("Выбор [1/2/3]: ").strip().lower()
        if raw in ("1", "llm", "л"):
            if llm_available:
                return "llm"
            print("LLM не настроена: добавь LLM_API_KEY в .env.")
            continue
        if raw in ("2", "prompt", "п", "промт"):
            return "prompt"
        if raw in ("3", "skip", "s", "пропустить", ""):
            return "skip"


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


def collect_task_images(
    session: requests.Session,
    auth: UchebnikSession,
    task: dict[str, Any],
    *,
    limit: int = 4,
) -> list[str]:
    """Скачать изображения задания и вернуть data:URL для vision-модели."""
    urls: list[str] = []
    _collect_image_urls(task.get("question_elements") or [], urls)

    unique: list[str] = []
    for url in urls:
        if url not in unique:
            unique.append(url)

    images: list[str] = []
    for raw_url in unique[:limit]:
        url = urllib.parse.urljoin(UCHEBNIK_BASE + "/", raw_url)
        try:
            response = session.get(
                url, headers=test_headers(auth), timeout=30
            )
            if not response.ok:
                response = session.get(url, timeout=30)
            if not response.ok:
                continue
            content_type = (response.headers.get("Content-Type") or "").split(";")[0]
            if not content_type.startswith("image/"):
                continue
            encoded = base64.b64encode(response.content).decode("ascii")
            images.append(f"data:{content_type};base64,{encoded}")
        except requests.RequestException:
            continue
    return images


def solve_task_with_llm(
    session: requests.Session,
    auth: UchebnikSession,
    config: LlmConfig,
    task: dict[str, Any],
    *,
    subject: str = "",
    title: str = "",
    wrong_answers: list[dict[str, Any]] | None = None,
    debug: bool = False,
) -> tuple[dict[str, Any], float, str] | None:
    task_type = answer_type(task)
    if task_type not in SUPPORTED_LLM_TYPES:
        print(
            f"⚠ LLM: тип {task_type or 'неизвестный'} пока не поддерживается."
        )
        return None

    prompt = build_llm_prompt(
        task,
        subject=subject,
        title=title,
        wrong_answers=wrong_answers,
    )
    images = (
        collect_task_images(session, auth, task)
        if config.send_images
        else []
    )
    if images:
        print(f"🖼 Передаю изображений в LLM: {len(images)}.")

    user_content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    for image in images:
        user_content.append(
            {"type": "image_url", "image_url": {"url": image}}
        )

    messages = [
        {
            "role": "system",
            "content": (
                "Ты — аккуратный решатель школьных заданий. "
                "Верни ТОЛЬКО JSON-объект без markdown:\n"
                '{"answer": "<ответ>", "confidence": 0.0, '
                '"reasoning": "<кратко>"}\n'
                "Поле answer должно быть строкой в формате, указанном "
                "в задании. Не добавляй пояснения вне JSON."
            ),
        },
        {"role": "user", "content": user_content},
    ]

    try:
        raw_text = llm_chat(
            config, messages, max_tokens=config.max_tokens, debug=debug
        )
    except CdzError as exc:
        message = str(exc).lower()
        if not images or not any(
            marker in message for marker in ("400", "422", "image")
        ):
            raise
        print(
            "⚠ LLM не приняла изображения — повторяю запрос без них. "
            "Для текстовой модели отключи изображения через LLM_IMAGES=0."
        )
        messages[1]["content"] = [{"type": "text", "text": prompt}]
        raw_text = llm_chat(
            config, messages, max_tokens=config.max_tokens, debug=debug
        )
    if debug:
        print("\n[LLM text]", raw_text[:3000])

    data = extract_json_object(raw_text)
    raw_answer = data.get("answer")
    if isinstance(raw_answer, str) and raw_answer.strip().startswith("{"):
        try:
            raw_answer = json.loads(raw_answer)
        except ValueError:
            pass
    if isinstance(raw_answer, dict):
        payload = dict(raw_answer)
        payload.setdefault("@answer_type", task_type)
    elif isinstance(raw_answer, list):
        if task_type == "answer/number":
            raw = ";".join(str(value) for value in raw_answer)
        elif task_type in ("answer/string", "answer/string/multiple"):
            raw = "|||".join(str(value) for value in raw_answer)
        else:
            raw = " ".join(str(value) for value in raw_answer)
        payload = build_answer(task, raw)
    elif raw_answer is None:
        print("⚠ LLM не вернула поле answer.")
        return None
    else:
        payload = build_answer(task, str(raw_answer))

    if payload is None:
        print("⚠ LLM вернула ответ в неверном формате.")
        return None

    ok, reason = validate_answer_payload(task, payload)
    if not ok:
        print(f"⚠ LLM вернула некорректный ответ: {reason}.")
        return None

    try:
        confidence = float(data.get("confidence", 0.5))
    except (TypeError, ValueError):
        confidence = 0.5
    if confidence > 1:
        confidence = confidence / 100 if confidence <= 100 else 1.0
    confidence = max(0.0, min(1.0, confidence))
    reasoning = str(data.get("reasoning") or "").strip()
    return payload, confidence, reasoning


# ---------------------------------------------------------------------------
# Отправка ответа
# ---------------------------------------------------------------------------


def submit_answer(
    session: requests.Session,
    auth: UchebnikSession,
    task_id: Any,
    attempt_id: Any,
    payload: dict[str, Any],
    *,
    dry_run: bool = False,
) -> bool:
    body = {
        "challenge_task_id": int(task_id),
        "challenge_attempt_id": (
            int(attempt_id) if attempt_id is not None else None
        ),
        "answer": payload,
    }

    print(f"[debug] answer: task_id={task_id}, attempt_id={attempt_id}")
    print(f"[debug] answer: payload={json.dumps(payload, ensure_ascii=False)[:200]}")

    if dry_run:
        print("\n[dry-run] Ответ не отправлен:")
        print(json.dumps(body, ensure_ascii=False, indent=2))
        return True

    boundary = "----geckoformboundary" + uuid.uuid4().hex
    body_str = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="request"; filename="blob"\r\n'
        "Content-Type: application/json\r\n\r\n"
        + json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        + f"\r\n--{boundary}--\r\n"
    )
    headers = {
        **test_headers(auth),
        "Content-Type": f"multipart/form-data; boundary={boundary}",
    }

    print(f"[debug] answer: отправка POST {ANSWER_URL}")
    try:
        resp = session.post(
            ANSWER_URL,
            headers=headers,
            data=body_str.encode("utf-8"),
            timeout=30,
        )
    except requests.RequestException as exc:
        print(f"✗ Сетевая ошибка: {exc}")
        print(f"[debug] answer: сетевая ошибка {exc}")
        return False

    print(f"[debug] answer: статус {resp.status_code}")

    if not resp.ok:
        print(f"✗ Сервер отклонил ответ: HTTP {resp.status_code}")
        print(f"[debug] answer: ответ сервера {resp.text[:500]}")
        return False

    text = (resp.text or "").strip()
    print(f"[debug] answer: тело ответа {text[:200]}")
    if text:
        print(f"✓ Ответ отправлен (HTTP {resp.status_code}): {text[:300]}")
    else:
        print(f"✓ Ответ отправлен (HTTP {resp.status_code})")
    return True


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

    def show_summary() -> None:
        try:
            bank = load_answer_bank(ANSWER_BANK_PATH)
        except CdzError:
            bank = {}
        print_first_task_summary(tasks, bank, already_answered)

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

    if dry_run:
        print("Режим dry-run: ничего не отправлено и попытка не завершена.")
        show_summary()
        return

    if submitted == 0 and not had_answers_before:
        print("Не отправлено ни одного ответа — завершать попытку не буду.")
        show_summary()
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
        show_summary()
        return

    if not challenge_id:
        print(
            "⚠ Неизвестен challenge_id — не могу завершить попытку. "
            "Ответы при этом уже отправлены. Заверши ЦДЗ вручную на сайте."
        )
        show_summary()
        return

    print("\nЗавершаю попытку...")
    result = complete_attempt(session, auth, challenge_id)
    if result is not None:
        print("✓ Попытка завершена.")
        if result:
            print(json.dumps(result, ensure_ascii=False, indent=2)[:2000])
    show_summary()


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
    ignore_known: bool = False,
    dry_run: bool = False,
    complete_mode: str = "auto",
    save_answers: bool = True,
    llm: LlmConfig | None = None,
    min_confidence: float = 0.6,
    debug_llm: bool = False,
    on_unknown: str = "ask",
    platform: bool = True,
    duration_minutes: float = 0.0,
    duration_jitter_minutes: float = 0.0,
    title_hint: str = "",
    subject_hint: str = "",
    task_numbers: set[int] | None = None,
) -> None:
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
            if ignore_known:
                print(
                    f"Источник ответов: попытка {source.get('attempt_id')} "
                    "(верные ответы игнорируются, все задания решает LLM)."
                )
            else:
                print(
                    "Источник ответов: попытка "
                    f"{source.get('attempt_id')} "
                    f"({source.get('got_score')}/{source.get('max_score')}), "
                    f"верных ответов: {len(source_answers)}."
                )
            if source_wrong:
                print(
                    "Неверных ответов в источнике: "
                    f"{len(source_wrong)} — передам их LLM как подсказку."
                )
        else:
            print(
                "⚠ Результаты попытки-источника пока недоступны. "
                "Буду использовать только банк ответов."
            )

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

    if answers_file and not ignore_known:
        explicit = load_answer_bank(Path(answers_file).expanduser())
        known.update(explicit)
        print(
            f"Дополнительный файл ответов: {answers_file} "
            f"({len(explicit)} шт.)."
        )

    if ignore_known:
        known = {}
        source_answers = {}
        print(
            "Известные ответы игнорируются — все задания будет решать LLM."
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
            save_path = save_attempt(item, challenge_id, attempt)
            print(f"Попытка сохранена: {save_path.relative_to(ROOT)}")

    tasks = all_tasks(attempt)
    if not tasks:
        raise CdzError("В попытке нет заданий.")
    ensure_task_numbers(task_numbers, len(tasks))

    def show_summary() -> None:
        print_first_task_summary(tasks, known, already_answered)

    pending_tasks = [
        task
        for number, (_group, task) in enumerate(tasks, start=1)
        if (task_numbers is None or number in task_numbers)
        and str(task.get("id")) not in already_answered
    ]

    subject = subject_hint or (item.subject if item else "")
    title = title_hint or (item.title if item else "")

    challenge_info: dict[str, Any] = {}
    if challenge_id and not ignore_known and pending_tasks:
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
                )
                if platform_answers:
                    known.update(platform_answers)
                    if save_answers and not dry_run:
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
                                "Банк ответов обновлён ответами платформы: "
                                f"{ANSWER_BANK_PATH.relative_to(ROOT)} "
                                f"(+{added})."
                            )

    task_ids = [str(task.get("id")) for _group, task in tasks]
    known_count = sum(1 for task_id in task_ids if task_id in known)
    wrong_count = sum(1 for task_id in task_ids if wrong_known.get(task_id))
    llm_state = "включена" if llm else "выключена"
    print(
        f"\nЗаданий: {len(tasks)}; известных ответов: {known_count}; "
        f"прошлых ошибок: {wrong_count}; LLM: {llm_state}."
    )
    if task_numbers is not None:
        print(
            "Диапазон заданий: "
            f"{format_task_numbers(task_numbers)}; "
            f"к выполнению: {len(pending_tasks)}."
        )

    attempt_id = attempt.get("challenge_attempt_id") or attempt.get("id")

    unresolved_tasks = [
        task
        for task in pending_tasks
        if str(task.get("id")) not in known
    ]
    if unresolved_tasks:
        action = choose_unknown_action(
            on_unknown=on_unknown,
            llm_available=llm is not None,
            remaining=len(unresolved_tasks),
        )
        if action == "prompt":
            if challenge_id and not title:
                challenge_info = (
                    get_challenge_info(session, auth, challenge_id) or {}
                )
                title = str(challenge_info.get("title") or "")
            external = ask_external_answers(
                unresolved_tasks,
                challenge_id=challenge_id,
                subject=subject,
                title=title,
                wrong_answers=wrong_known,
            )
            if external:
                known.update(external)
            # Пользователь явно выбрал внешнюю нейросеть — LLM не подключаем.
            llm = None
        elif action == "skip":
            llm = None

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
        if not payload and llm:
            print("\n🤖 Решаю через LLM...")
            try:
                solution = solve_task_with_llm(
                    session,
                    auth,
                    llm,
                    task,
                    subject=subject,
                    title=title,
                    wrong_answers=wrong_known.get(task_id),
                    debug=debug_llm,
                )
            except LlmQuotaExceeded:
                raise
            except CdzError as exc:
                print(f"\n⚠ LLM: {exc}")
                solution = None

            if solution:
                candidate, confidence, reasoning = solution
                if reasoning:
                    print(f"LLM: {reasoning[:700]}")
                print(
                    f"LLM уверенность: {confidence:.0%} "
                    f"(порог {min_confidence:.0%})."
                )
                if confidence >= min_confidence:
                    payload = candidate
                else:
                    print(
                        "⚠ Уверенность ниже порога — ответ не отправляю."
                    )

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
        show_summary()
        return

    answered_total = sum(
        1 for task_id in task_ids if task_id in already_answered
    )
    all_answered = answered_total == len(tasks)
    print(
        f"Итог: отправлено {submitted}, пропущено {skipped}, "
        f"с ошибкой {failed}; решено {answered_total} из {len(tasks)}."
    )

    if not all_answered:
        print(
            "⚠ Не на все задания есть ответы. "
            "Чтобы не завершать ЦДЗ частично, попытка оставлена открытой."
        )
        if complete_mode != "yes":
            show_summary()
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
        show_summary()
        return

    if not challenge_id:
        print(
            "⚠ Неизвестен challenge_id — не могу завершить попытку. "
            "Заверши ЦДЗ вручную на сайте."
        )
        show_summary()
        return

    print("\nЗавершаю попытку...")
    result = complete_attempt(session, auth, challenge_id)
    if result is None:
        show_summary()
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

    show_summary()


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
    headers = test_headers(auth)
    headers["X-Mes-Subsystem"] = "library"
    params: dict[str, Any] = {"page": page, "per_page": per_page}
    if grade is not None:
        params["class_level_ids"] = str(grade)
    if tag:
        params["tags"] = tag
    if alias:
        params["aliases"] = alias
    if search:
        params["search"] = search

    resp = session.get(
        LIBRARY_SEARCH_URL, headers=headers, params=params, timeout=60
    )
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


def cmd_list(args: argparse.Namespace) -> int:
    cfg = load_config()
    session = make_session(cfg.token)
    date_from, date_to = resolve_period(args)

    if args.json:
        items = collect_cdz(session, cfg, date_from, date_to, workers=args.workers)
        print(
            json.dumps(
                [asdict(item) for item in items],
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print(
        f"Ищу ЦДЗ с {date_from.isoformat()} по {date_to.isoformat()}..."
    )
    items = collect_cdz(session, cfg, date_from, date_to, workers=args.workers)
    print_cdz_list(items)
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
            print(
                f"Заданий: {info.get('task_total_count', '?')}; "
                f"попыток уже: {info.get('number_of_attempt', '?')}; "
                f"последняя попытка: {info.get('last_attempt_id') or '—'}"
            )
            if info.get("task_total_count"):
                ensure_task_numbers(
                    task_numbers, int(info["task_total_count"])
                )

        print("Начинаю новую попытку...")
        attempt = start_attempt(session, auth, challenge_id, player)

        save_path = save_attempt(item, challenge_id, attempt)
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
    )
    return 0


def cmd_auto(args: argparse.Namespace) -> int:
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
            print(
                f"Заданий: {info.get('task_total_count', '?')}; "
                f"попыток уже: {info.get('number_of_attempt', '?')}; "
                f"последняя попытка: {info.get('last_attempt_id') or '—'}"
            )
            if info.get("task_total_count"):
                ensure_task_numbers(
                    task_numbers, int(info["task_total_count"])
                )

    if auth is None:
        auth = authenticate_uchebnik(session, cfg)

    llm: LlmConfig | None = None
    if args.solver != "off":
        try:
            llm = load_llm_config(
                model=args.llm_model,
                base_url=args.llm_base_url,
                send_images=False if args.no_llm_images else None,
            )
        except CdzError as exc:
            if args.solver == "llm":
                raise
            print(f"\n⚠ LLM не настроена: {exc}")
        if llm:
            images_state = "вкл" if llm.send_images else "выкл"
            print(
                f"\nLLM: {llm.model} ({llm.base_url}); "
                f"изображения: {images_state}."
            )
        elif args.solver == "llm":
            raise CdzError(
                "LLM не настроена. Добавь в .env для Cloudflare Workers AI:\n"
                "  LLM_API_KEY=токен_API\n"
                "  LLM_ACCOUNT_ID=id_аккаунта\n"
                "  LLM_BASE_URL=https://api.cloudflare.com/client/v4/"
                "accounts/{account_id}/ai/v1\n"
                f"  LLM_MODEL={CLOUDFLARE_LLM_MODEL}\n"
                "Токен: https://dash.cloudflare.com/profile/api-tokens\n"
                "Account ID: https://dash.cloudflare.com (справа)"
            )
        else:
            print(
                "\nLLM не настроена (нет LLM_API_KEY) — "
                "работаю только по банку и завершённым попыткам."
            )

    if not 0.0 <= args.min_confidence <= 1.0:
        raise CdzError("--min-confidence должен быть от 0 до 1.")
    if args.duration < 0:
        raise CdzError("--duration не может быть отрицательным.")
    if args.duration_jitter < 0:
        raise CdzError("--duration-jitter не может быть отрицательным.")

    if args.ignore_known and llm is None:
        raise CdzError(
            "--ignore-known требует настроенной LLM: укажи --solver llm "
            "и заполни LLM_API_KEY в .env."
        )
    if args.on_unknown == "llm" and llm is None:
        raise CdzError(
            "--on-unknown llm требует настроенной LLM: укажи --solver llm "
            "и заполни LLM_API_KEY в .env."
        )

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
        ignore_known=args.ignore_known,
        dry_run=args.dry_run,
        complete_mode=args.complete,
        save_answers=not args.no_save_answers,
        llm=llm,
        min_confidence=args.min_confidence,
        debug_llm=args.debug_llm,
        on_unknown=args.on_unknown,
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
    )
    return 0


def cmd_llm_check(args: argparse.Namespace) -> int:
    cfg = load_llm_config(
        model=args.llm_model, base_url=args.llm_base_url, send_images=False
    )
    if not cfg:
        raise CdzError(
            "LLM не настроена. Заполни LLM_API_KEY и LLM_ACCOUNT_ID в .env."
        )
    print(f"LLM: {cfg.model}")
    print(f"Endpoint: {cfg.base_url}")
    print("Отправляю тестовый запрос...")
    text = llm_chat(
        cfg,
        [{"role": "user", "content": "Ответь ровно одним словом: работает"}],
        max_tokens=50,
        temperature=0.0,
        debug=args.debug_llm,
    )
    print("Ответ LLM:", text)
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
            "  python cdz.py auto --index 1 --source-attempt 423744210\n"
            "  python cdz.py auto --index 1 --solver llm\n"
            "  python cdz.py auto --index 1 --duration 15 --duration-jitter 3\n"
            "  python cdz.py auto --index 1 --on-unknown prompt\n"
            "  python cdz.py auto --index 1 --dry-run\n"
            "  python cdz.py llm-check\n"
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

    library_parser = subparsers.add_parser(
        "library", help="найти материалы в библиотеке МЭШ (например, ЦДЗ)"
    )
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
    add_period_args(list_parser)
    list_parser.add_argument(
        "--json", action="store_true", help="вывести список в JSON"
    )
    list_parser.set_defaults(func=cmd_list)

    solve_parser = subparsers.add_parser(
        "solve", help="запустить ЦДЗ и ввести ответы вручную"
    )
    add_period_args(solve_parser)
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
    add_period_args(auto_parser)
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
        "--ignore-known",
        dest="ignore_known",
        action="store_true",
        help=(
            "не использовать банк и попытки-источники: все задания "
            "решать через LLM (для проверки)"
        ),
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
        "--solver",
        choices=("auto", "off", "llm"),
        default="auto",
        help=(
            "чем решать неизвестные задания: auto — LLM, если настроена, "
            "off — только банк, llm — требовать LLM (по умолчанию auto)"
        ),
    )
    auto_parser.add_argument(
        "--min-confidence",
        type=float,
        default=0.6,
        help="минимальная уверенность LLM для отправки ответа (0..1)",
    )
    auto_parser.add_argument(
        "--llm-model",
        help=(
            "модель LLM (по умолчанию из LLM_MODEL; для Cloudflare — "
            f"{CLOUDFLARE_LLM_MODEL})"
        ),
    )
    auto_parser.add_argument(
        "--llm-base-url",
        help="OpenAI-совместимый base URL LLM (по умолчанию из LLM_BASE_URL)",
    )
    auto_parser.add_argument(
        "--no-llm-images",
        dest="no_llm_images",
        action="store_true",
        help="не отправлять изображения в LLM (для текстовых моделей)",
    )
    auto_parser.add_argument(
        "--debug-llm",
        action="store_true",
        help="показывать сырые запросы и ответы LLM",
    )
    auto_parser.add_argument(
        "--on-unknown",
        choices=("ask", "llm", "prompt", "skip"),
        default="ask",
        help=(
            "что делать с заданиями без готового ответа: ask — спросить "
            "(по умолчанию), llm — решать через LLM, prompt — выдать промт "
            "для внешней нейросети, skip — пропустить"
        ),
    )
    auto_parser.add_argument(
        "--no-platform",
        dest="no_platform",
        action="store_true",
        help="не искать ответы через preview-режим библиотеки МЭШ",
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

    llm_check_parser = subparsers.add_parser(
        "llm-check",
        help="проверить настройки LLM и отправить тестовый запрос",
    )
    llm_check_parser.add_argument(
        "--llm-model", help="переопределить модель"
    )
    llm_check_parser.add_argument(
        "--llm-base-url", help="переопределить base URL"
    )
    llm_check_parser.add_argument(
        "--debug-llm",
        action="store_true",
        help="показать сырой ответ LLM",
    )
    llm_check_parser.set_defaults(func=cmd_llm_check)

    show_parser = subparsers.add_parser(
        "show", help="показать задания из сохранённой попытки"
    )
    show_parser.add_argument("file", help="путь к JSON попытки")
    show_parser.set_defaults(func=cmd_show)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        print("\nВыход.")
        return 130
    except CdzError as exc:
        print(f"\nОшибка: {exc}", file=sys.stderr)
        return 1
    except requests.RequestException as exc:
        print(f"\nСетевая ошибка: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
