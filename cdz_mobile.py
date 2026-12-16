#!/usr/bin/env python3
"""Мост между Android-приложением (Chaquopy) и логикой cdz.py.

Все публичные функции возвращают JSON-строку в формате
``{"ok": true, ...}`` или ``{"ok": false, "error": "..."}``. Это
позволяет вызывать их из Kotlin без преобразования сложных Python-объектов
и тестировать логику обычными моками без реальной сети.
"""

from __future__ import annotations

import contextlib
import functools
import io
import json
import logging
import os
import re
import threading
import traceback
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger("cdz.mobile")

_cdz_module: Any | None = None
_configured_root: str | None = None
_init_lock = threading.RLock()
_print_lock = threading.RLock()
_logging_configured = False


def _dumps(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _ok(**data: Any) -> str:
    return _dumps({"ok": True, **data})


def _error(message: str, **data: Any) -> str:
    return _dumps({"ok": False, "error": message, **data})


def _api(func: Callable[..., str]) -> Callable[..., str]:
    """Превратить исключение в аккуратный JSON-ответ для интерфейса."""

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> str:
        try:
            return func(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - ошибка уходит в UI
            message = str(exc).strip() or exc.__class__.__name__
            module = _cdz_module
            try:
                if module is not None:
                    module.logger.error(
                        "Android bridge %s: %s\n%s",
                        func.__name__,
                        message,
                        traceback.format_exc(),
                    )
                else:
                    logger.error(
                        "Android bridge %s: %s\n%s",
                        func.__name__,
                        message,
                        traceback.format_exc(),
                    )
            except Exception:  # noqa: BLE001 - логирование не должно ломать ответ
                pass
            return _error(message)

    return wrapper


def _get_cdz() -> Any:
    """Импортировать cdz.py после того, как задан CDZ_DATA_ROOT."""
    global _cdz_module, _logging_configured
    with _init_lock:
        if _cdz_module is not None:
            return _cdz_module
        if not os.environ.get("CDZ_DATA_ROOT"):
            raise RuntimeError(
                "Не задан каталог данных. Сначала вызовите configure()."
            )
        import cdz as module  # noqa: PLC0415 - импорт после настройки ROOT

        try:
            module.configure_console()
        except Exception:  # noqa: BLE001 - на Android консоль не обязательна
            pass
        if not _logging_configured:
            try:
                Path(os.environ["CDZ_DATA_ROOT"]).mkdir(
                    parents=True, exist_ok=True
                )
                module.setup_logging("INFO", console=False)
                _logging_configured = True
            except Exception:  # noqa: BLE001 - лог не критичен для работы
                pass
        _cdz_module = module
        return module


def _capture_stdout(func: Callable[[], Any]) -> tuple[Any, str]:
    """Перехватить print из cdz.py и вернуть результат и текст."""
    buffer = io.StringIO()
    with _print_lock:
        with contextlib.redirect_stdout(buffer):
            result = func()
    return result, buffer.getvalue().strip()


def _clean_token(value: str | None) -> str:
    text = str(value or "").strip()
    if text.lower().startswith("bearer "):
        text = text[7:].strip()
    return text


def _parse_iso_date(value: str, label: str) -> date:
    text = str(value or "").strip()
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError(
            f"{label}: дата {text!r} в неверном формате. Нужно YYYY-MM-DD."
        ) from exc


def _token_status(cdz: Any) -> dict[str, Any]:
    token = cdz.get_env("MESH_TOKEN") or cdz.get_env("MESH_JWT_TOKEN") or ""
    refresh_token = bool(cdz.get_env("MESH_REFRESH_TOKEN"))
    refresh_link = str(
        getattr(cdz, "MESH_REFRESH_LINK", "")
        or "https://school.mos.ru/"
    )
    if not token:
        return {
            "has_token": False,
            "refresh_token": refresh_token,
            "seconds_left": None,
            "expiry_text": "",
            "status": "missing",
            "label": "Токен не задан",
            "refresh_link": refresh_link,
        }
    seconds = cdz.token_seconds_left(token)
    expiry = cdz.token_expiry_text(token)
    if seconds is None:
        status = "unknown"
        label = "Токен задан (срок неизвестен)"
    elif seconds <= 0:
        status = "expired"
        label = "Токен истёк"
    elif seconds <= 300:
        status = "expiring"
        label = "Токен до " + expiry
    else:
        status = "valid"
        label = "Токен до " + expiry
    return {
        "has_token": True,
        "refresh_token": refresh_token,
        "seconds_left": seconds,
        "expiry_text": expiry,
        "status": status,
        "label": label,
        "refresh_link": refresh_link,
    }


def _progress_payload(summary: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": str(summary.get("status") or "none"),
        "status_text": str(summary.get("status_text") or ""),
        "attempts_used": summary.get("attempts_used"),
        "attempts_max": summary.get("attempts_max"),
        "best_got": summary.get("best_got"),
        "best_max": summary.get("best_max"),
        "last_got": summary.get("last_got"),
        "last_max": summary.get("last_max"),
        "completed_count": int(summary.get("completed_count") or 0),
        "open_count": int(summary.get("open_count") or 0),
    }


def _item_payload(
    item: Any,
    progress: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "index": int(getattr(item, "index", 0) or 0),
        "event_date": str(getattr(item, "event_date", "") or ""),
        "subject": str(getattr(item, "subject", "") or ""),
        "title": str(getattr(item, "title", "") or ""),
        "homework_entry_id": int(
            getattr(item, "homework_entry_id", 0) or 0
        ),
        "material_uuid": str(getattr(item, "material_uuid", "") or ""),
        "description": str(getattr(item, "description", "") or ""),
        "event_id": getattr(item, "event_id", None),
        "progress": (
            _progress_payload(progress) if progress is not None else None
        ),
    }


def _item_from_payload(cdz: Any, payload: dict[str, Any] | None) -> Any:
    data = payload or {}
    homework_entry_id = int(data.get("homework_entry_id") or 0)
    material_uuid = str(data.get("material_uuid") or "")
    if not homework_entry_id or not material_uuid:
        raise ValueError("В данных ЦДЗ нет homework_entry_id/material_uuid.")
    event_id = data.get("event_id")
    try:
        event_id_int = int(event_id) if event_id not in (None, "") else None
    except (TypeError, ValueError):
        event_id_int = None
    return cdz.CdzItem(
        index=int(data.get("index") or 0),
        event_date=str(data.get("event_date") or ""),
        subject=str(data.get("subject") or "Без предмета"),
        title=str(data.get("title") or "ЦДЗ"),
        homework_entry_id=homework_entry_id,
        material_uuid=material_uuid,
        description=str(data.get("description") or ""),
        event_id=event_id_int,
    )


def _item_key(homework_entry_id: Any, material_uuid: Any) -> str:
    return f"{int(homework_entry_id or 0)}:{str(material_uuid or '')}"


def _meta_item(cdz: Any, meta: dict[str, Any], payload: dict[str, Any],
               challenge_id: str) -> Any:
    data = payload.get("item") if isinstance(payload.get("item"), dict) else {}
    if data.get("homework_entry_id") and data.get("material_uuid"):
        return _item_from_payload(cdz, data)
    try:
        homework_id = int(meta.get("homework_entry_id") or 0)
    except (TypeError, ValueError):
        homework_id = 0
    subject = str(meta.get("subject") or data.get("subject") or "ЦДЗ")
    title = str(
        meta.get("title")
        or data.get("title")
        or f"Попытка {challenge_id}"
    )
    return cdz.CdzItem(
        index=0,
        event_date=str(meta.get("event_date") or data.get("event_date") or ""),
        subject=subject,
        title=title,
        homework_entry_id=homework_id,
        material_uuid=str(meta.get("material_uuid") or ""),
    )


def _parse_task_numbers(cdz: Any, raw: Any, total: int) -> set[int] | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    parser = getattr(cdz, "parse_task_numbers", None)
    if parser is None:
        return None
    return parser(text, total)


def _resolve_task_numbers(
    cdz: Any,
    include_raw: Any,
    skip_raw: Any,
    total: int,
) -> set[int] | None:
    """Применить список «не решать» к выбранным заданиям."""
    included = _parse_task_numbers(cdz, include_raw, total)
    excluded = _parse_task_numbers(cdz, skip_raw, total)
    if not excluded:
        return included
    base = set(range(1, total + 1)) if included is None else set(included)
    remaining = base - excluded
    if not remaining:
        raise ValueError(
            "Не осталось заданий для решения: все выбранные задания исключены."
        )
    return remaining


def _snapshot_item_key(meta: dict[str, Any], path: Path) -> str:
    try:
        homework_id = int(meta.get("homework_entry_id") or 0)
    except (TypeError, ValueError):
        homework_id = 0
    material_uuid = str(meta.get("material_uuid") or "")
    if homework_id and material_uuid:
        return _item_key(homework_id, material_uuid)
    return f"attempt:{path}"


def _load_attempt_snapshot(cdz: Any, save_path: str) -> dict[str, Any]:
    path = Path(str(save_path)).expanduser()
    meta, attempt = cdz.load_attempt_file(path)
    tasks_raw = cdz.all_tasks(attempt)
    total = len(tasks_raw)
    # Для UI «отвечено» — только реально отправленные в эту попытку ответы.
    sent_answers = {
        str(k): v
        for k, v in (meta.get("answers") or {}).items()
        if isinstance(v, dict)
    }

    tasks: list[dict[str, Any]] = []
    for number, (_group, task) in enumerate(tasks_raw, start=1):
        task_id = str(task.get("id"))
        task_type = str(cdz.answer_type(task) or "")
        type_label = str(
            cdz.TYPE_LABELS.get(task_type, task_type or "неизвестный тип")
        )
        question = str(cdz.format_question(task) or "")
        detail, _ = _capture_stdout(
            lambda: cdz.print_task(task, number, total)
        )
        cleaned_lines = [
            line
            for line in str(detail).splitlines()
            if not re.fullmatch(r"[=-]{4,}", line.strip())
        ]
        detail_text = "\n".join(cleaned_lines).strip() or question
        payload = sent_answers.get(task_id)
        answer_text = ""
        if isinstance(payload, dict):
            try:
                answer_text = str(
                    cdz.render_answer_payload(
                        task, payload, text_answers=True
                    )
                )
            except Exception:  # noqa: BLE001 - покажем JSON как запасной вариант
                answer_text = json.dumps(payload, ensure_ascii=False)
        instruction = str(
            cdz.TYPE_INSTRUCTIONS.get(
                task_type, "Введи JSON-ответ вручную."
            )
        )
        tasks.append(
            {
                "number": number,
                "task_id": task_id,
                "type": task_type,
                "type_label": type_label,
                "question": question,
                "detail": detail_text,
                "instruction": instruction,
                "answered": isinstance(payload, dict),
                "answer_text": answer_text,
            }
        )

    attempt_id = (
        attempt.get("challenge_attempt_id") or attempt.get("id")
        if isinstance(attempt, dict)
        else None
    )
    challenge_id = str(meta.get("challenge_id") or "")
    return {
        "save_path": str(path),
        "challenge_id": challenge_id,
        "attempt_id": attempt_id,
        "subject": str(meta.get("subject") or ""),
        "title": str(meta.get("title") or ""),
        "event_date": str(meta.get("event_date") or ""),
        "homework_entry_id": meta.get("homework_entry_id"),
        "material_uuid": meta.get("material_uuid"),
        "item_key": _snapshot_item_key(meta, path),
        "saved_at": str(meta.get("saved_at") or ""),
        "answered_count": sum(1 for item in tasks if item["answered"]),
        "total": total,
        "tasks": tasks,
    }


# ---------------------------------------------------------------------------
# Публичный API для Kotlin
# ---------------------------------------------------------------------------


@_api
def configure(data_root: str) -> str:
    """Задать приватный каталог данных приложения до импорта cdz.py."""
    global _configured_root
    root = Path(str(data_root)).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    with _init_lock:
        os.environ["CDZ_DATA_ROOT"] = str(root)
        _configured_root = str(root)
    cdz = _get_cdz()
    return _ok(
        data_root=str(root),
        version=str(getattr(cdz, "__version__", "")),
    )


@_api
def get_version() -> str:
    cdz = _get_cdz()
    return _ok(version=str(getattr(cdz, "__version__", "")),
               refresh_link=str(cdz.MESH_REFRESH_LINK))


@_api
def get_refresh_link() -> str:
    cdz = _get_cdz()
    return _ok(url=str(cdz.MESH_REFRESH_LINK))


@_api
def get_token_status() -> str:
    cdz = _get_cdz()
    return _ok(**_token_status(cdz))


@_api
def get_tokens() -> str:
    cdz = _get_cdz()
    return _ok(
        token=str(
            cdz.get_env("MESH_TOKEN")
            or cdz.get_env("MESH_JWT_TOKEN")
            or ""
        ),
        refresh_token=str(cdz.get_env("MESH_REFRESH_TOKEN") or ""),
    )


@_api
def save_token(token: str, refresh_token: str = "") -> str:
    cdz = _get_cdz()
    clean_token = _clean_token(token)
    clean_refresh = _clean_token(refresh_token)
    old_token = cdz.get_env("MESH_TOKEN") or ""
    old_refresh = cdz.get_env("MESH_REFRESH_TOKEN") or ""
    updates: dict[str, str] = {}
    if clean_token != old_token:
        updates["MESH_TOKEN"] = clean_token
    if clean_refresh != old_refresh:
        updates["MESH_REFRESH_TOKEN"] = clean_refresh
    if updates:
        cdz.update_env_file(updates)
        for key, value in updates.items():
            os.environ[key] = value
    return _ok(**_token_status(cdz), changed=bool(updates))


@_api
def check_token() -> str:
    cdz = _get_cdz()
    cfg = cdz.load_config()
    return _ok(
        **_token_status(cdz),
        profile_id=str(cfg.profile_id),
        person_id=str(cfg.person_id),
        message=(
            f"Токен в порядке: profile_id={cfg.profile_id}, "
            f"person_id={cfg.person_id}."
        ),
    )


@_api
def list_cdz(
    date_from: str,
    date_to: str,
    with_progress: bool = True,
) -> str:
    cdz = _get_cdz()
    start = _parse_iso_date(date_from, "Начало периода")
    end = _parse_iso_date(date_to, "Конец периода")
    if start > end:
        raise ValueError("Дата начала больше даты конца.")
    cfg = cdz.load_config()
    session = cdz.make_session(cfg.token)
    items = cdz.collect_cdz(session, cfg, start, end, workers=12)

    progress: dict[tuple[int, str], dict[str, Any]] = {}
    if with_progress and items:
        try:
            auth = cdz.authenticate_uchebnik(session, cfg)
            progress = cdz.collect_cdz_progress(
                session, cfg, auth, items, workers=6
            )
        except Exception as exc:  # noqa: BLE001
            # Список важнее баллов: показываем его без прогресса.
            logger.warning("Не удалось загрузить баллы ЦДЗ: %s", exc)

    payload = [
        _item_payload(
            item,
            progress.get(
                (item.homework_entry_id, item.material_uuid)
            ),
        )
        for item in items
    ]
    return _ok(
        date_from=start.isoformat(),
        date_to=end.isoformat(),
        count=len(items),
        items=payload,
    )


@_api
def start_manual_attempt(item_json: str) -> str:
    cdz = _get_cdz()
    data = json.loads(item_json) if isinstance(item_json, str) else {}
    item = _item_from_payload(cdz, data)
    cfg = cdz.load_config()
    session = cdz.make_session(cfg.token)
    player = cdz.resolve_player_url(session, cfg, item)
    challenge_id = str(player.get("challenge_id") or "")
    if not challenge_id:
        raise ValueError("Не удалось определить challenge_id ЦДЗ.")
    auth = cdz.authenticate_uchebnik(session, cfg)
    attempt = cdz.start_attempt(session, auth, challenge_id, player)
    save_path = cdz.save_attempt(item, challenge_id, attempt)
    meta, loaded_attempt = cdz.load_attempt_file(save_path)
    attempt_id = (
        loaded_attempt.get("challenge_attempt_id")
        or loaded_attempt.get("id")
        or attempt.get("challenge_attempt_id")
        or attempt.get("id")
    )
    total = len(cdz.all_tasks(loaded_attempt))
    return _ok(
        save_path=str(save_path),
        challenge_id=challenge_id,
        attempt_id=attempt_id,
        subject=item.subject,
        title=item.title,
        event_date=item.event_date,
        item_key=_item_key(item.homework_entry_id, item.material_uuid),
        answered=len(meta.get("answers") or {}),
        total=total,
        message="Ручная попытка создана.",
    )


@_api
def run_auto_job(payload_json: str) -> str:
    cdz = _get_cdz()
    payload = json.loads(payload_json) if isinstance(payload_json, str) else {}
    if not isinstance(payload, dict):
        payload = {}
    mode = str(payload.get("mode") or "new")
    complete_mode = str(payload.get("complete_mode") or "auto")
    if complete_mode not in {"auto", "yes", "no"}:
        raise ValueError(
            "Недопустимый режим завершения. Используй auto, yes или no."
        )
    reanswer = bool(payload.get("reanswer"))
    duration_minutes = float(payload.get("duration_minutes") or 0)
    jitter_minutes = float(payload.get("duration_jitter_minutes") or 0)
    if duration_minutes < 0:
        raise ValueError("Время решения не может быть отрицательным.")
    if jitter_minutes < 0:
        raise ValueError("Погрешность не может быть отрицательной.")

    cfg = cdz.load_config()
    session = cdz.make_session(cfg.token)

    if mode == "existing":
        raw_path = str(payload.get("save_path") or "").strip()
        if not raw_path:
            raise ValueError("Не указан файл открытой попытки.")
        save_path = Path(raw_path).expanduser()
        meta, attempt = cdz.load_attempt_file(save_path)
        challenge_id = str(
            payload.get("challenge_id")
            or meta.get("challenge_id")
            or ""
        )
        if not challenge_id:
            raise ValueError(
                "Неизвестен challenge_id — auto-прохождение недоступно."
            )
        item = _meta_item(cdz, meta, payload, challenge_id)
        tasks_total = len(cdz.all_tasks(attempt))
        task_numbers = _resolve_task_numbers(
            cdz,
            payload.get("task_numbers"),
            payload.get("skip_task_numbers"),
            tasks_total,
        )
        already_answered = (
            {} if reanswer else dict(meta.get("answers") or {})
        )
        auth = cdz.authenticate_uchebnik(session, cfg)
        cdz.run_auto(
            session,
            auth,
            challenge_id=challenge_id,
            attempt=attempt,
            item=item,
            player=None,
            save_path=save_path,
            already_answered=already_answered,
            dry_run=False,
            complete_mode=complete_mode,
            save_answers=True,
            platform=True,
            duration_minutes=duration_minutes,
            duration_jitter_minutes=jitter_minutes,
            title_hint=item.title,
            subject_hint=item.subject,
            task_numbers=task_numbers,
            text_answers=False,
        )
        meta_after, attempt_after = cdz.load_attempt_file(save_path)
        total = len(cdz.all_tasks(attempt_after))
        answered = len(meta_after.get("answers") or {})
        attempt_id = (
            attempt_after.get("challenge_attempt_id")
            or attempt_after.get("id")
        )
        return _ok(
            save_path=str(save_path),
            challenge_id=challenge_id,
            attempt_id=attempt_id,
            subject=item.subject,
            title=item.title,
            event_date=item.event_date,
            item_key=_snapshot_item_key(meta_after, save_path),
            answered=answered,
            total=total,
            mode="existing",
            message=f"Auto завершено: ответов {answered}/{total}.",
        )

    if mode != "new":
        raise ValueError("Неизвестный режим запуска auto.")

    raw_item = payload.get("item")
    item = _item_from_payload(
        cdz, raw_item if isinstance(raw_item, dict) else {}
    )
    player = cdz.resolve_player_url(session, cfg, item)
    challenge_id = str(player.get("challenge_id") or "")
    if not challenge_id:
        raise ValueError("Не удалось определить challenge_id ЦДЗ.")
    auth = cdz.authenticate_uchebnik(session, cfg)
    attempt = cdz.start_attempt(session, auth, challenge_id, player)
    save_path = cdz.save_attempt(item, challenge_id, attempt)
    tasks_total = len(cdz.all_tasks(attempt))
    task_numbers = _resolve_task_numbers(
        cdz,
        payload.get("task_numbers"),
        payload.get("skip_task_numbers"),
        tasks_total,
    )
    try:
        cdz.run_auto(
            session,
            auth,
            challenge_id=challenge_id,
            attempt=attempt,
            item=item,
            player=player,
            save_path=save_path,
            already_answered={},
            dry_run=False,
            complete_mode=complete_mode,
            save_answers=True,
            platform=True,
            duration_minutes=duration_minutes,
            duration_jitter_minutes=jitter_minutes,
            title_hint=item.title,
            subject_hint=item.subject,
            task_numbers=task_numbers,
            text_answers=False,
        )
    except Exception as exc:  # noqa: BLE001 - вернуть сохранённую попытку
        message = str(exc).strip() or exc.__class__.__name__
        failed_attempt_id = (
            attempt.get("challenge_attempt_id") or attempt.get("id")
        )
        return _error(
            message,
            save_path=str(save_path),
            challenge_id=challenge_id,
            attempt_id=failed_attempt_id,
            subject=item.subject,
            title=item.title,
            event_date=item.event_date,
            item_key=_item_key(
                item.homework_entry_id, item.material_uuid
            ),
            partial=True,
        )
    meta_after, attempt_after = cdz.load_attempt_file(save_path)
    total = len(cdz.all_tasks(attempt_after))
    answered = len(meta_after.get("answers") or {})
    attempt_id = (
        attempt_after.get("challenge_attempt_id")
        or attempt_after.get("id")
    )
    return _ok(
        save_path=str(save_path),
        challenge_id=challenge_id,
        attempt_id=attempt_id,
        subject=item.subject,
        title=item.title,
        event_date=item.event_date,
        item_key=_item_key(
            item.homework_entry_id, item.material_uuid
        ),
        answered=answered,
        total=total,
        mode="new",
        message=f"Auto завершено: ответов {answered}/{total}.",
    )


@_api
def load_attempt(save_path: str) -> str:
    cdz = _get_cdz()
    snapshot = _load_attempt_snapshot(cdz, save_path)
    return _ok(**snapshot)


@_api
def send_answer(save_path: str, task_id: str, raw_answer: str) -> str:
    cdz = _get_cdz()
    path = Path(str(save_path)).expanduser()
    meta, attempt = cdz.load_attempt_file(path)
    raw = str(raw_answer or "").strip()
    if not raw:
        raise ValueError("Введи ответ перед отправкой.")
    tasks = cdz.all_tasks(attempt)
    task = None
    task_number = 0
    for number, (_group, candidate) in enumerate(tasks, start=1):
        if str(candidate.get("id")) == str(task_id):
            task = candidate
            task_number = number
            break
    if task is None:
        raise ValueError("Задание не найдено в попытке.")

    payload, parse_output = _capture_stdout(
        lambda: cdz.build_answer(task, raw)
    )
    if not isinstance(payload, dict):
        raise ValueError(
            parse_output
            or "Не удалось разобрать ответ. Проверь формат и подсказку."
        )

    cfg = cdz.load_config()
    session = cdz.make_session(cfg.token)
    auth = cdz.authenticate_uchebnik(session, cfg)
    attempt_id = attempt.get("challenge_attempt_id") or attempt.get("id")
    ok, submit_output = _capture_stdout(
        lambda: cdz.submit_answer(
            session,
            auth,
            task.get("id"),
            attempt_id,
            payload,
            dry_run=False,
        )
    )
    if not ok:
        raise RuntimeError(
            submit_output
            or "Сервер не принял ответ (подробности в журнале)."
        )
    cdz.update_saved_answers(path, task.get("id"), payload)
    try:
        answer_text = str(
            cdz.render_answer_payload(task, payload, text_answers=True)
        )
    except Exception:  # noqa: BLE001 - покажем JSON как запасной вариант
        answer_text = json.dumps(payload, ensure_ascii=False)
    return _ok(
        task_id=str(task.get("id")),
        task_number=task_number,
        payload=payload,
        answer_text=answer_text,
        output=submit_output,
        message=f"Ответ на задание {task_number} отправлен.",
    )


@_api
def complete_attempt(save_path: str, challenge_id: str = "") -> str:
    cdz = _get_cdz()
    path = Path(str(save_path)).expanduser()
    meta, attempt = cdz.load_attempt_file(path)
    resolved_challenge_id = str(
        challenge_id or meta.get("challenge_id") or ""
    )
    if not resolved_challenge_id:
        raise ValueError("Неизвестен challenge_id — завершение недоступно.")
    attempt_id = attempt.get("challenge_attempt_id") or attempt.get("id")

    cfg = cdz.load_config()
    session = cdz.make_session(cfg.token)
    auth = cdz.authenticate_uchebnik(session, cfg)
    result, output = _capture_stdout(
        lambda: cdz.complete_attempt(
            session, auth, resolved_challenge_id
        )
    )
    if result is None:
        raise RuntimeError(
            output
            or "Не удалось завершить попытку (подробности в журнале)."
        )
    final_result = None
    try:
        final_result = cdz.fetch_attempt_result(
            session, auth, resolved_challenge_id, attempt_id
        )
    except Exception:  # noqa: BLE001 - результат может быть ещё не готов
        final_result = None
    summary = ""
    if final_result:
        _, summary = _capture_stdout(
            lambda: cdz.print_result_summary(final_result)
        )
    if not summary:
        summary = "Тест завершён, попытка отправлена на проверку."
    return _ok(
        challenge_id=resolved_challenge_id,
        attempt_id=attempt_id,
        summary=summary,
        message="Тест завершён — попытка отправлена на проверку.",
    )
