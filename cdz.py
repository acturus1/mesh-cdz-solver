#!/usr/bin/env python3
"""
ЦДЗ МЭШ — интерактивный помощник.

Что умеет:
  * показывает список цифровых домашних заданий (ЦДЗ) из дневника МЭШ;
  * запускает выбранное ЦДЗ и получает все задания;
  * показывает задания, варианты ответа и картинки;
  * даёт ввести ответ вручную и сразу отправляет его в ЦДЗ;
  * автоматически проходит ЦДЗ по своим завершённым попыткам и банку ответов;
  * решает новые задания через LLM (Gemini, Groq, OpenRouter и др.);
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

Данные для авторизации берутся из .env:
  MESH_TOKEN   — токен дневника school.mos.ru (Bearer ...)
  PROFILE_ID   — id профиля ученика (число)
  PERSON_ID    — guid ученика (необязательно, можно достать из токена)
  LLM_API_KEY  — ключ OpenAI-совместимого LLM API (необязательно)
  LLM_BASE_URL — endpoint LLM (по умолчанию Gemini)
  LLM_MODEL    — модель LLM (по умолчанию gemini-2.5-flash)
"""

from __future__ import annotations

import argparse
import base64
import json
import os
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
ANSWER_BANK_PATH = ROOT / "answers" / "task_answers.json"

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


DEFAULT_LLM_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
DEFAULT_LLM_MODEL = "gemini-2.5-flash"


@dataclass
class LlmConfig:
    api_key: str
    base_url: str
    model: str
    timeout: int = 120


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
) -> LlmConfig | None:
    """Загрузить настройки OpenAI-совместимого LLM API (Gemini, Groq, ...)."""
    api_key = (
        get_env("LLM_API_KEY")
        or get_env("GEMINI_API_KEY")
        or get_env("GOOGLE_API_KEY")
    )
    if not api_key:
        return None

    resolved_base = (
        base_url
        or get_env("LLM_BASE_URL")
        or DEFAULT_LLM_BASE_URL
    ).rstrip("/")
    resolved_model = model or get_env("LLM_MODEL") or DEFAULT_LLM_MODEL
    timeout_raw = get_env("LLM_TIMEOUT", "120")
    try:
        timeout = max(10, int(timeout_raw))
    except (TypeError, ValueError):
        timeout = 120
    return LlmConfig(
        api_key=api_key,
        base_url=resolved_base,
        model=resolved_model,
        timeout=timeout,
    )


# ---------------------------------------------------------------------------
# HTTP-клиенты дневника и библиотеки
# ---------------------------------------------------------------------------


def make_session(token: str) -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    # Этих двух cookie достаточно и для school.mos.ru, и для OAuth в uchebnik.mos.ru.
    session.cookies.set("auth_token", token, domain=".mos.ru", path="/")
    session.cookies.set("aupd_token", token, domain=".mos.ru", path="/")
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

    resp = session.get(auth_url, timeout=30)
    check_response(resp, "Ошибка OAuth-авторизации в библиотеке МЭШ")

    code = None
    candidates = [resp.url or ""] + [h.headers.get("Location", "") for h in resp.history]
    candidates.append(resp.text or "")
    for candidate in candidates:
        match = re.search(r"code=([a-f0-9-]+)", urllib.parse.unquote(candidate))
        if match:
            code = match.group(1)
            break

    if not code:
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
    resp = session.get(
        f"{UCHEBNIK_BASE}/webtests/exam/rest/secure/challenge/{challenge_id}/info",
        headers=test_headers(auth),
        timeout=30,
    )
    if not resp.ok:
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
    resp = session.post(
        f"{UCHEBNIK_BASE}/webtests/exam/rest/secure/challenge/"
        f"{challenge_id}/start-attempt",
        headers=test_headers(auth),
        json=body,
        timeout=30,
    )
    check_response(resp, "Не удалось начать попытку прохождения ЦДЗ")
    data = resp.json()
    if not data.get("challenge_attempt_id") and not data.get("id"):
        raise CdzError(
            "Сервер не вернул id попытки:\n"
            + json.dumps(data, ensure_ascii=False)[:500]
        )
    data.setdefault("challenge_attempt_id", data.get("id"))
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

            feedback = task.get("answer_feedback") or {}
            score = task.get("score") or 0
            max_score = task.get("max_score") or 0
            is_correct = feedback.get("correctness") == "CORRECT"
            if not is_correct and max_score and score >= max_score:
                is_correct = True
            if not is_correct:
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
# LLM-решатель (OpenAI-совместимый API: Gemini, Groq, OpenRouter, ...)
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


def extract_json_object(text: str) -> dict[str, Any]:
    """Достать первый JSON-объект из ответа модели, даже если есть ```json."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)

    decoder = json.JSONDecoder()
    for index, char in enumerate(cleaned):
        if char != "{":
            continue
        try:
            value, _end = decoder.raw_decode(cleaned[index:])
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    raise CdzError("LLM не вернула JSON-объект.")


def llm_chat(
    config: LlmConfig,
    messages: list[dict[str, Any]],
    *,
    max_tokens: int = 2000,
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

        choices = data.get("choices") or []
        if not choices:
            raise CdzError("LLM API вернула пустой ответ.")
        content = (choices[0].get("message") or {}).get("content")
        if isinstance(content, list):
            content = "".join(
                str(part.get("text") or "")
                for part in content
                if isinstance(part, dict)
            )
        if not isinstance(content, str) or not content.strip():
            raise CdzError("LLM API вернула пустой текст ответа.")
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
    task: dict[str, Any], *, subject: str = "", title: str = ""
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
    debug: bool = False,
) -> tuple[dict[str, Any], float, str] | None:
    task_type = answer_type(task)
    if task_type not in SUPPORTED_LLM_TYPES:
        print(
            f"⚠ LLM: тип {task_type or 'неизвестный'} пока не поддерживается."
        )
        return None

    prompt = build_llm_prompt(task, subject=subject, title=title)
    images = collect_task_images(session, auth, task)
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

    raw_text = llm_chat(config, messages, debug=debug)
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

    try:
        resp = session.post(
            ANSWER_URL,
            headers=headers,
            data=body_str.encode("utf-8"),
            timeout=30,
        )
    except requests.RequestException as exc:
        print(f"✗ Сетевая ошибка: {exc}")
        return False

    if not resp.ok:
        print(f"✗ Сервер отклонил ответ: HTTP {resp.status_code}")
        print((resp.text or "")[:1000])
        return False

    text = (resp.text or "").strip()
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
) -> None:
    attempt_id = attempt.get("challenge_attempt_id") or attempt.get("id")
    if not attempt_id:
        raise CdzError("В файле попытки нет challenge_attempt_id.")

    tasks = all_tasks(attempt)
    if not tasks:
        raise CdzError("В попытке нет заданий.")

    already_answered = already_answered or {}
    had_answers_before = bool(already_answered)
    submitted = 0
    skipped = 0
    failed = 0

    print(f"\nВ попытке {len(tasks)} заданий. Попытка №{attempt_id}.")
    print("Enter — пропустить задание, q — выйти, ? — помощь.")

    for number, (_group, task) in enumerate(tasks, start=1):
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
        return

    if submitted == 0 and not had_answers_before:
        print("Не отправлено ни одного ответа — завершать попытку не буду.")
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
        return

    if not challenge_id:
        print(
            "⚠ Неизвестен challenge_id — не могу завершить попытку. "
            "Ответы при этом уже отправлены. Заверши ЦДЗ вручную на сайте."
        )
        return

    print("\nЗавершаю попытку...")
    result = complete_attempt(session, auth, challenge_id)
    if result is not None:
        print("✓ Попытка завершена.")
        if result:
            print(json.dumps(result, ensure_ascii=False, indent=2)[:2000])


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
    llm: LlmConfig | None = None,
    min_confidence: float = 0.6,
    debug_llm: bool = False,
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
    if source:
        source_result = fetch_attempt_result(
            session,
            auth,
            challenge_id,
            source.get("attempt_id"),
        )
        if source_result:
            source_answers = extract_correct_answers(source_result)
            print(
                "Источник ответов: попытка "
                f"{source.get('attempt_id')} "
                f"({source.get('got_score')}/{source.get('max_score')}), "
                f"верных ответов: {len(source_answers)}."
            )
        else:
            print(
                "⚠ Результаты попытки-источника пока недоступны. "
                "Буду использовать только банк ответов."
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
            save_path = save_attempt(item, challenge_id, attempt)
            print(f"Попытка сохранена: {save_path.relative_to(ROOT)}")

    tasks = all_tasks(attempt)
    if not tasks:
        raise CdzError("В попытке нет заданий.")

    task_ids = [str(task.get("id")) for _group, task in tasks]
    known_count = sum(1 for task_id in task_ids if task_id in known)
    llm_state = "включена" if llm else "выключена"
    print(
        f"\nЗаданий: {len(tasks)}; известных ответов: {known_count}; "
        f"LLM: {llm_state}."
    )
    if not known_count and not llm:
        raise CdzError(
            "Не найдено ни одного правильного ответа и LLM не включена. "
            "Укажи --source-attempt, --answers или --solver llm."
        )

    attempt_id = attempt.get("challenge_attempt_id") or attempt.get("id")
    subject = item.subject if item else ""
    title = item.title if item else ""

    submitted = 0
    skipped = 0
    failed = 0
    unresolved = 0

    for number, (_group, task) in enumerate(tasks, start=1):
        task_id = str(task.get("id"))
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
                    debug=debug_llm,
                )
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
        return

    if not challenge_id:
        print(
            "⚠ Неизвестен challenge_id — не могу завершить попытку. "
            "Заверши ЦДЗ вручную на сайте."
        )
        return

    print("\nЗавершаю попытку...")
    result = complete_attempt(session, auth, challenge_id)
    if result is None:
        return
    print("✓ Попытка завершена.")
    if result:
        print(json.dumps(result, ensure_ascii=False, indent=2)[:2000])

    final_result = fetch_attempt_result(
        session, auth, challenge_id, attempt_id
    )
    print_result_summary(final_result)

    if save_answers and final_result:
        verified = extract_correct_answers(final_result)
        if verified:
            merged = load_answer_bank(ANSWER_BANK_PATH)
            merged.update(verified)
            save_answer_bank(ANSWER_BANK_PATH, merged)
            print(
                "Банк ответов обновлён проверенными ответами: "
                f"{ANSWER_BANK_PATH.relative_to(ROOT)} "
                f"(+{len(verified)})."
            )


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
    )
    return 0


def cmd_auto(args: argparse.Namespace) -> int:
    cfg = load_config()
    session = make_session(cfg.token)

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

    if auth is None:
        auth = authenticate_uchebnik(session, cfg)

    llm: LlmConfig | None = None
    if args.solver != "off":
        llm = load_llm_config(
            model=args.llm_model, base_url=args.llm_base_url
        )
        if llm:
            print(f"\nLLM: {llm.model} ({llm.base_url})")
        elif args.solver == "llm":
            raise CdzError(
                "LLM не настроена. Добавь в .env:\n"
                "  LLM_API_KEY=твой_ключ\n"
                f"  LLM_BASE_URL={DEFAULT_LLM_BASE_URL}\n"
                f"  LLM_MODEL={DEFAULT_LLM_MODEL}\n"
                "Ключ Gemini можно получить здесь: "
                "https://aistudio.google.com/apikey"
            )
        else:
            print(
                "\nLLM не настроена (нет LLM_API_KEY) — "
                "работаю только по банку и завершённым попыткам."
            )

    if not 0.0 <= args.min_confidence <= 1.0:
        raise CdzError("--min-confidence должен быть от 0 до 1.")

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
        llm=llm,
        min_confidence=args.min_confidence,
        debug_llm=args.debug_llm,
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
            "  python cdz.py auto --index 1 --source-attempt 423744210\n"
            "  python cdz.py auto --index 1 --solver llm\n"
            "  python cdz.py auto --index 1 --dry-run\n"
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
        help="модель LLM (по умолчанию из LLM_MODEL или gemini-2.5-flash)",
    )
    auto_parser.add_argument(
        "--llm-base-url",
        help="OpenAI-совместимый base URL LLM (по умолчанию из LLM_BASE_URL)",
    )
    auto_parser.add_argument(
        "--debug-llm",
        action="store_true",
        help="показывать сырые запросы и ответы LLM",
    )
    auto_parser.set_defaults(func=cmd_auto)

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
