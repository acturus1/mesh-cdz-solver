#!/usr/bin/env python3
"""Графический интерфейс PySide6 для работы с ЦДЗ МЭШ."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import traceback
from datetime import date
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QDate, QThread, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

import cdz

_UNSET = object()


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------


class EmittingStream(io.TextIOBase):
    """Поток, который отправляет напечатанный текст в Qt-сигнал."""

    def __init__(self, signal: Signal) -> None:
        super().__init__()
        self._signal = signal

    def write(self, text: str) -> int:
        if text:
            self._signal.emit(str(text))
        return len(text)

    def flush(self) -> None:
        pass


class TaskThread(QThread):
    """Выполнить функцию в фоне, перенаправив print в сигнал output."""

    output = Signal(str)
    succeeded = Signal(object)
    failed = Signal(str, str)

    def __init__(self, func: Callable[[], Any], parent: QWidget | None = None):
        super().__init__(parent)
        self._func = func

    def run(self) -> None:
        stream = EmittingStream(self.output)
        try:
            with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(
                stream
            ):
                result = self._func()
        except Exception as exc:  # noqa: BLE001 - показываем пользователю
            self.failed.emit(str(exc), traceback.format_exc())
        else:
            self.succeeded.emit(result)


def capture_output(func: Callable[[], None]) -> str:
    """Перехватить print из функций cdz.py и вернуть строку."""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        func()
    return buffer.getvalue().rstrip()


def qdate_to_date(value: QDate) -> date:
    return date(value.year(), value.month(), value.day())


def readonly_item(text: str) -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    item.setFlags(
        Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled
    )
    return item


# ---------------------------------------------------------------------------
# Главное окно
# ---------------------------------------------------------------------------


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("ЦДЗ МЭШ — помощник")
        self.resize(1400, 920)

        self.cfg: cdz.Config | None = None
        self.session: Any = None
        self.auth: cdz.UchebnikSession | None = None
        self.items: list[cdz.CdzItem] = []
        self.selected_item: cdz.CdzItem | None = None
        self.progress_by_key: dict[tuple[int, str], dict[str, Any]] = {}
        self.pending_progress = False
        self.item: cdz.CdzItem | None = None
        self.player: dict[str, Any] | None = None
        self.challenge_id = ""
        self.save_path: Path | None = None
        self.meta: dict[str, Any] = {}
        self.attempt: dict[str, Any] | None = None
        self.tasks: list[tuple[dict[str, Any], dict[str, Any]]] = []
        self.current_prompt = ""
        self.worker: TaskThread | None = None
        self.busy = False

        self._build_ui()
        self._refresh_token_status()
        self._update_controls()

    # ------------------------------------------------------------------
    # Построение интерфейса
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(10, 10, 10, 10)

        # Верхняя строка состояния токена.
        token_row = QHBoxLayout()
        self.token_label = QLabel("Проверяю токен...")
        self.token_label.setWordWrap(True)
        token_row.addWidget(self.token_label, 1)

        self.check_token_btn = QPushButton("Проверить токен")
        self.check_token_btn.clicked.connect(self.on_check_token)
        token_row.addWidget(self.check_token_btn)

        self.token_link_btn = QPushButton("Ссылка для токена")
        self.token_link_btn.clicked.connect(self.open_token_link)
        token_row.addWidget(self.token_link_btn)
        main_layout.addLayout(token_row)

        # Основная рабочая область: сверху список и управление, снизу вкладки.
        vertical_splitter = QSplitter(Qt.Orientation.Vertical)
        main_layout.addWidget(vertical_splitter, 1)

        top_splitter = QSplitter(Qt.Orientation.Horizontal)
        vertical_splitter.addWidget(top_splitter)

        # --- Левая панель: список ЦДЗ ---
        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 0, 0)

        period_group = QGroupBox("Период дневника")
        period_layout = QHBoxLayout(period_group)
        self.date_from = QDateEdit()
        self.date_from.setCalendarPopup(True)
        self.date_from.setDisplayFormat("yyyy-MM-dd")
        self.date_from.setDate(QDate.currentDate().addDays(-14))
        self.date_to = QDateEdit()
        self.date_to.setCalendarPopup(True)
        self.date_to.setDisplayFormat("yyyy-MM-dd")
        self.date_to.setDate(QDate.currentDate().addDays(7))
        period_layout.addWidget(QLabel("С"))
        period_layout.addWidget(self.date_from)
        period_layout.addWidget(QLabel("по"))
        period_layout.addWidget(self.date_to)
        self.show_list_btn = QPushButton("Показать ЦДЗ")
        self.show_list_btn.clicked.connect(self.on_show_list)
        period_layout.addWidget(self.show_list_btn)
        left_layout.addWidget(period_group)

        self.cdz_table = QTableWidget(0, 7)
        self.cdz_table.setHorizontalHeaderLabels(
            ["№", "Дата", "Предмет", "ЦДЗ", "Попытки", "Баллы", "Статус"]
        )
        self.cdz_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.cdz_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.cdz_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.cdz_table.verticalHeader().setVisible(False)
        header = self.cdz_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        self.cdz_table.setColumnWidth(2, 170)
        self.cdz_table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.cdz_table.itemSelectionChanged.connect(self.on_cdz_selected)
        left_layout.addWidget(self.cdz_table, 1)

        self.selected_label = QLabel("ЦДЗ не выбрано")
        self.selected_label.setWordWrap(True)
        left_layout.addWidget(self.selected_label)

        self.selected_progress_label = QLabel("")
        self.selected_progress_label.setWordWrap(True)
        self.selected_progress_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        left_layout.addWidget(self.selected_progress_label)

        left_buttons = QHBoxLayout()
        self.start_attempt_btn = QPushButton("Начать попытку")
        self.start_attempt_btn.clicked.connect(self.on_start_attempt)
        left_buttons.addWidget(self.start_attempt_btn)
        self.open_attempt_btn = QPushButton("Открыть попытку…")
        self.open_attempt_btn.clicked.connect(self.on_open_attempt_file)
        left_buttons.addWidget(self.open_attempt_btn)
        self.refresh_progress_btn = QPushButton("Обновить баллы")
        self.refresh_progress_btn.clicked.connect(self.on_load_progress)
        left_buttons.addWidget(self.refresh_progress_btn)
        left_layout.addLayout(left_buttons)

        top_splitter.addWidget(left_widget)

        # --- Правая панель: запуск и задания ---
        right_widget = QWidget()
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(0, 0, 0, 0)

        self.attempt_label = QLabel("Попытка не выбрана")
        self.attempt_label.setWordWrap(True)
        self.attempt_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        right_layout.addWidget(self.attempt_label)

        # Группа auto.
        self.auto_group = QGroupBox("Автоматическое прохождение")
        auto_layout = QVBoxLayout(self.auto_group)
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)

        self.tasks_edit = QLineEdit()
        self.tasks_edit.setPlaceholderText(
            "например, 1-3 (пусто — все задания)"
        )
        self.tasks_edit.textChanged.connect(self._on_tasks_range_changed)
        form.addRow("Задания:", self.tasks_edit)

        duration_row = QHBoxLayout()
        self.duration_spin = QDoubleSpinBox()
        self.duration_spin.setRange(0.0, 240.0)
        self.duration_spin.setDecimals(1)
        self.duration_spin.setSuffix(" мин")
        duration_row.addWidget(QLabel("Время:"))
        duration_row.addWidget(self.duration_spin)
        duration_row.addWidget(QLabel("±"))
        self.jitter_spin = QDoubleSpinBox()
        self.jitter_spin.setRange(0.0, 120.0)
        self.jitter_spin.setDecimals(1)
        self.jitter_spin.setSuffix(" мин")
        duration_row.addWidget(self.jitter_spin)
        duration_row.addStretch(1)
        form.addRow("", duration_row)

        self.complete_combo = QComboBox()
        self.complete_combo.addItem(
            "auto — завершить, если решены все задания", "auto"
        )
        self.complete_combo.addItem(
            "yes — завершить даже частично", "yes"
        )
        self.complete_combo.addItem("no — не завершать", "no")
        form.addRow("Завершение:", self.complete_combo)

        answers_row = QHBoxLayout()
        self.answers_file_edit = QLineEdit()
        self.answers_file_edit.setPlaceholderText(
            "необязательный JSON с ответами для --answers"
        )
        answers_row.addWidget(self.answers_file_edit, 1)
        self.browse_answers_btn = QPushButton("Выбрать…")
        self.browse_answers_btn.clicked.connect(self.on_browse_answers_file)
        answers_row.addWidget(self.browse_answers_btn)
        form.addRow("Файл ответов:", answers_row)
        auto_layout.addLayout(form)

        options_row = QHBoxLayout()
        self.text_answers_cb = QCheckBox("Ответы текстом")
        self.text_answers_cb.stateChanged.connect(
            self.on_text_answers_changed
        )
        options_row.addWidget(self.text_answers_cb)
        self.no_platform_cb = QCheckBox("Без библиотеки")
        options_row.addWidget(self.no_platform_cb)
        self.no_save_cb = QCheckBox("Не пополнять банк")
        options_row.addWidget(self.no_save_cb)
        self.dry_run_cb = QCheckBox("Dry-run")
        options_row.addWidget(self.dry_run_cb)
        self.reanswer_cb = QCheckBox("Повторно отправлять")
        options_row.addWidget(self.reanswer_cb)
        options_row.addStretch(1)
        auto_layout.addLayout(options_row)

        auto_buttons = QHBoxLayout()
        self.run_auto_btn = QPushButton("Запустить auto")
        self.run_auto_btn.setDefault(True)
        self.run_auto_btn.clicked.connect(self.on_run_auto)
        auto_buttons.addWidget(self.run_auto_btn)
        self.complete_btn = QPushButton("Завершить попытку")
        self.complete_btn.clicked.connect(self.on_complete_attempt)
        auto_buttons.addWidget(self.complete_btn)
        auto_buttons.addStretch(1)
        auto_layout.addLayout(auto_buttons)
        right_layout.addWidget(self.auto_group)

        # Группа ручного ответа и список заданий.
        self.manual_group = QGroupBox("Задания и ручной ответ")
        manual_layout = QVBoxLayout(self.manual_group)

        self.task_table = QTableWidget(0, 4)
        self.task_table.setHorizontalHeaderLabels(
            ["№", "Тип", "Вопрос", "Ответ"]
        )
        self.task_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.task_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.task_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.task_table.verticalHeader().setVisible(False)
        task_header = self.task_table.horizontalHeader()
        task_header.setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents
        )
        task_header.setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents
        )
        task_header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        task_header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.task_table.itemSelectionChanged.connect(self.on_task_selected)
        manual_layout.addWidget(self.task_table, 1)

        self.task_detail = QTextEdit()
        self.task_detail.setReadOnly(True)
        self.task_detail.setMaximumHeight(160)
        self.task_detail.setFont(QFont("monospace", 9))
        manual_layout.addWidget(self.task_detail)

        self.instruction_label = QLabel("")
        self.instruction_label.setWordWrap(True)
        manual_layout.addWidget(self.instruction_label)

        answer_row = QHBoxLayout()
        self.answer_input = QPlainTextEdit()
        self.answer_input.setMaximumHeight(64)
        self.answer_input.setPlaceholderText("Введи ответ…")
        answer_row.addWidget(self.answer_input, 1)
        self.send_answer_btn = QPushButton("Отправить ответ")
        self.send_answer_btn.clicked.connect(self.on_send_answer)
        answer_row.addWidget(self.send_answer_btn)
        manual_layout.addLayout(answer_row)

        right_layout.addWidget(self.manual_group, 1)
        top_splitter.addWidget(right_widget)
        top_splitter.setStretchFactor(0, 3)
        top_splitter.setStretchFactor(1, 2)
        top_splitter.setSizes([780, 520])

        # --- Нижние вкладки ---
        self.output_tabs = QTabWidget()

        self.log_edit = QPlainTextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setFont(QFont("monospace", 9))
        self.output_tabs.addTab(self.log_edit, "Журнал")

        self.summary_edit = QTextEdit()
        self.summary_edit.setReadOnly(True)
        self.summary_edit.setFont(QFont("monospace", 9))
        self.output_tabs.addTab(self.summary_edit, "Итоговая сводка")

        prompt_widget = QWidget()
        prompt_layout = QVBoxLayout(prompt_widget)
        prompt_layout.setContentsMargins(0, 0, 0, 0)
        self.prompt_edit = QTextEdit()
        self.prompt_edit.setReadOnly(True)
        self.prompt_edit.setFont(QFont("monospace", 9))
        prompt_layout.addWidget(self.prompt_edit, 1)
        prompt_buttons = QHBoxLayout()
        self.copy_prompt_btn = QPushButton("Копировать промт")
        self.copy_prompt_btn.clicked.connect(self.on_copy_prompt)
        prompt_buttons.addWidget(self.copy_prompt_btn)
        self.save_prompt_btn = QPushButton("Сохранить промт")
        self.save_prompt_btn.clicked.connect(self.on_save_prompt_clicked)
        prompt_buttons.addWidget(self.save_prompt_btn)
        prompt_buttons.addStretch(1)
        prompt_layout.addLayout(prompt_buttons)
        self.output_tabs.addTab(prompt_widget, "Промт для нейросети")

        vertical_splitter.addWidget(self.output_tabs)
        vertical_splitter.setStretchFactor(0, 3)
        vertical_splitter.setStretchFactor(1, 2)

        # Индикатор выполнения в строке состояния.
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setFixedWidth(150)
        self.progress.setVisible(False)
        self.statusBar().addPermanentWidget(self.progress)

    # ------------------------------------------------------------------
    # Состояние и управление
    # ------------------------------------------------------------------

    def _refresh_token_status(self) -> None:
        token = cdz.get_env("MESH_TOKEN") or ""
        refresh_token = bool(cdz.get_env("MESH_REFRESH_TOKEN"))
        if not token:
            text = "MESH_TOKEN не задан"
            color = "#b3261e"
        else:
            seconds = cdz.token_seconds_left(token)
            if seconds is None:
                text = "MESH_TOKEN задан (срок неизвестен)"
                color = "#555555"
            elif seconds > 0:
                text = (
                    "MESH_TOKEN действует до "
                    + cdz.token_expiry_text(token)
                )
                color = "#1b7f3a" if seconds > 300 else "#b26a00"
            else:
                text = (
                    "MESH_TOKEN истёк ("
                    + cdz.token_expiry_text(token)
                    + ")"
                )
                color = "#b3261e"
        refresh_text = (
            "автообновление: да" if refresh_token else "автообновление: нет"
        )
        self.token_label.setText(f"{text} · {refresh_text}")
        self.token_label.setStyleSheet(
            f"color: {color}; font-weight: 600;"
        )

    def _set_busy(self, busy: bool, message: str = "") -> None:
        self.busy = busy
        self.progress.setVisible(busy)
        if busy and message:
            self.statusBar().showMessage(message)
        elif not busy:
            self.statusBar().clearMessage()
        self._update_controls()

    def _update_controls(self) -> None:
        busy = self.busy
        has_attempt = self.attempt is not None
        has_selected = self.selected_item is not None
        has_task = has_attempt and self.task_table.currentRow() >= 0

        self.show_list_btn.setEnabled(not busy)
        self.check_token_btn.setEnabled(not busy)
        self.open_attempt_btn.setEnabled(not busy)
        self.refresh_progress_btn.setEnabled(not busy and bool(self.items))
        self.start_attempt_btn.setEnabled(not busy and has_selected)
        self.auto_group.setEnabled(not busy and has_attempt)
        self.manual_group.setEnabled(not busy and has_attempt)
        self.run_auto_btn.setEnabled(not busy and has_attempt)
        self.complete_btn.setEnabled(
            not busy and has_attempt and bool(self.challenge_id)
        )
        self.send_answer_btn.setEnabled(not busy and has_task)
        self.copy_prompt_btn.setEnabled(bool(self.current_prompt))
        self.save_prompt_btn.setEnabled(bool(self.current_prompt))

    def _run_job(
        self,
        title: str,
        func: Callable[[], Any],
        on_success: Callable[[Any], None],
    ) -> None:
        if self.worker is not None and self.worker.isRunning():
            return
        self._set_busy(True, title)
        self._append_log(f"\n▶ {title}\n")
        worker = TaskThread(func, self)
        worker.output.connect(self._append_log)
        worker.succeeded.connect(on_success)
        worker.failed.connect(self._on_job_failed)
        worker.finished.connect(self._on_job_finished)
        self.worker = worker
        worker.start()

    def _on_job_finished(self) -> None:
        self.worker = None
        self._set_busy(False)
        if self.pending_progress:
            self.pending_progress = False
            QTimer.singleShot(0, self.on_load_progress)

    def _on_job_failed(self, message: str, tb: str) -> None:
        cdz.logger.error("GUI: ошибка выполнения\n%s", tb)
        self._append_log(f"\nОшибка: {message}\n")
        if tb:
            self._append_log(tb + "\n")
        self.statusBar().showMessage("Ошибка")
        if cdz.MESH_REFRESH_LINK in message or "MESH_TOKEN" in message:
            self._show_token_error(message)
        else:
            QMessageBox.critical(self, "Ошибка", message)

    def _show_token_error(self, message: str) -> None:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Токен МЭШ")
        box.setText("Не удалось авторизоваться по токену.")
        box.setInformativeText(message)
        open_btn = box.addButton(
            "Открыть ссылку", QMessageBox.ButtonRole.ActionRole
        )
        close_btn = box.addButton(QMessageBox.StandardButton.Close)
        box.exec()
        if box.clickedButton() is open_btn:
            self.open_token_link()
        elif box.clickedButton() is close_btn:
            pass

    def _append_log(self, text: str) -> None:
        if not text:
            return
        cursor = self.log_edit.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.log_edit.setTextCursor(cursor)
        self.log_edit.insertPlainText(text)
        self.log_edit.ensureCursorVisible()

    def open_token_link(self) -> None:
        QDesktopServices.openUrl(QUrl(cdz.MESH_REFRESH_LINK))

    # ------------------------------------------------------------------
    # Токен и список ЦДЗ
    # ------------------------------------------------------------------

    def on_check_token(self) -> None:
        def job() -> cdz.Config:
            return cdz.load_config()

        def done(cfg: cdz.Config) -> None:
            if self.cfg is None or self.cfg.token != cfg.token:
                self.session = None
                self.auth = None
            self.cfg = cfg
            self._refresh_token_status()
            self._append_log(
                "Токен в порядке: "
                f"profile_id={cfg.profile_id}, person_id={cfg.person_id}.\n"
            )
            self.statusBar().showMessage("Токен проверен")

        self._run_job("Проверка токена…", job, done)

    def on_show_list(self) -> None:
        date_from = qdate_to_date(self.date_from.date())
        date_to = qdate_to_date(self.date_to.date())
        if date_from > date_to:
            QMessageBox.warning(
                self, "Период", "Дата начала больше даты конца."
            )
            return

        def job() -> tuple[cdz.Config, Any, list[cdz.CdzItem]]:
            cfg = cdz.load_config()
            session = cdz.make_session(cfg.token)
            items = cdz.collect_cdz(
                session, cfg, date_from, date_to, workers=12
            )
            return cfg, session, items

        def done(result: tuple[cdz.Config, Any, list[cdz.CdzItem]]) -> None:
            cfg, session, items = result
            self.cfg = cfg
            self.session = session
            self.auth = None
            self._refresh_token_status()
            self.items = items
            self.progress_by_key.clear()
            self._fill_cdz_table()
            self.pending_progress = bool(items)
            if items:
                self._append_log(
                    f"Найдено ЦДЗ: {len(items)}. "
                    "Загружаю количество попыток и баллы…\n"
                )
            self.statusBar().showMessage(f"Найдено ЦДЗ: {len(items)}")

        self._run_job(
            f"Загрузка ЦДЗ за {date_from} — {date_to}…", job, done
        )

    @staticmethod
    def _item_key(item: cdz.CdzItem) -> tuple[int, str]:
        return (int(item.homework_entry_id), str(item.material_uuid))

    def _progress_for(self, item: cdz.CdzItem) -> dict[str, Any] | None:
        return self.progress_by_key.get(self._item_key(item))

    @staticmethod
    def _attempts_label(summary: dict[str, Any] | None) -> str:
        if summary is None:
            return "…"
        if summary.get("status") == "error":
            return "?"
        used = summary.get("attempts_used")
        maximum = summary.get("attempts_max")
        if used is None:
            return "?"
        return f"{used}/{maximum}" if maximum else str(used)

    @staticmethod
    def _score_label(summary: dict[str, Any] | None) -> str:
        if summary is None:
            return "…"
        if summary.get("status") == "error":
            return "?"
        got = summary.get("best_got")
        maximum = summary.get("best_max")
        if got is None or maximum is None or maximum <= 0:
            return "—"
        return f"{got}/{maximum}"

    @staticmethod
    def _status_label(summary: dict[str, Any] | None) -> str:
        if summary is None:
            return "…"
        if summary.get("status") == "error":
            return "? ошибка"
        status = summary.get("status")
        if status == "completed":
            return "✓ выполнено"
        if status == "open":
            return "● открыта"
        if status == "none":
            return "— нет попыток"
        return str(summary.get("status_text") or "?")

    @staticmethod
    def _status_color(summary: dict[str, Any] | None) -> str:
        if summary is None:
            return "#777777"
        if summary.get("status") == "error":
            return "#b3261e"
        if summary.get("status") == "completed":
            return "#1b7f3a"
        if summary.get("status") == "open":
            return "#b26a00"
        return "#666666"

    @staticmethod
    def _format_attempt_time(value: Any) -> str:
        text = str(value or "").strip()
        if not text:
            return "—"
        return text.replace("T", " ")[:16]

    def _progress_tooltip(self, summary: dict[str, Any] | None) -> str:
        if summary is None:
            return "Попытки и баллы ещё не загружены."
        if summary.get("status") == "error":
            return "Не удалось получить прогресс:\n" + str(
                summary.get("error") or "неизвестная ошибка"
            )

        lines: list[str] = []
        used = summary.get("attempts_used")
        maximum = summary.get("attempts_max")
        if used is not None:
            lines.append(
                f"Попыток: {used}"
                + (f" из {maximum}" if maximum else "")
            )
        completed = summary.get("completed_count") or 0
        open_count = summary.get("open_count") or 0
        if completed or open_count:
            lines.append(
                f"Завершено: {completed}; открыто: {open_count}"
            )

        attempts = summary.get("attempts") or []
        if attempts:
            lines.append("")
            for attempt in attempts:
                number = attempt.get("attempt_num") or "?"
                got = attempt.get("got_score")
                maximum_score = attempt.get("max_score")
                if attempt.get("complete_attempt"):
                    score = (
                        f"{got}/{maximum_score}"
                        if got is not None and maximum_score is not None
                        else "баллы неизвестны"
                    )
                    lines.append(
                        f"№{number}: {score}, завершена "
                        + self._format_attempt_time(
                            attempt.get("complete_attempt")
                        )
                    )
                else:
                    lines.append(
                        f"№{number}: открыта с "
                        + self._format_attempt_time(
                            attempt.get("start_attempt")
                        )
                    )
        else:
            lines.append("Попыток пока нет.")
        return "\n".join(lines)

    def _selected_progress_text(
        self, summary: dict[str, Any] | None
    ) -> str:
        if summary is None:
            return "Попытки и баллы: загружаются…"
        if summary.get("status") == "error":
            return "Попытки и баллы: не удалось загрузить"
        parts = [
            f"Попытки: {self._attempts_label(summary)}",
            f"Лучший балл: {self._score_label(summary)}",
            f"Статус: {summary.get('status_text') or '—'}",
        ]
        last_got = summary.get("last_got")
        last_max = summary.get("last_max")
        if last_got is not None and last_max is not None:
            parts.append(f"Последняя: {last_got}/{last_max}")
        return " · ".join(parts)

    def _update_selected_progress(self) -> None:
        if self.selected_item is None:
            self.selected_progress_label.clear()
            self.selected_progress_label.setToolTip("")
            return
        summary = self._progress_for(self.selected_item)
        self.selected_progress_label.setText(
            self._selected_progress_text(summary)
        )
        self.selected_progress_label.setToolTip(
            self._progress_tooltip(summary)
        )

    def _set_progress_row(self, row: int, item: cdz.CdzItem) -> None:
        summary = self._progress_for(item)
        values = [
            self._attempts_label(summary),
            self._score_label(summary),
            self._status_label(summary),
        ]
        tooltip = self._progress_tooltip(summary)
        for col, value in enumerate(values, start=4):
            cell = self.cdz_table.item(row, col)
            if cell is None:
                cell = readonly_item(value)
                self.cdz_table.setItem(row, col, cell)
            else:
                cell.setText(value)
            cell.setToolTip(tooltip)
            if col == 6:
                cell.setForeground(QColor(self._status_color(summary)))
        for col in range(4):
            cell = self.cdz_table.item(row, col)
            if cell is not None:
                cell.setToolTip(tooltip)

    def _fill_cdz_table(self) -> None:
        self.cdz_table.blockSignals(True)
        self.cdz_table.setRowCount(len(self.items))
        for row, item in enumerate(self.items):
            cells = [
                str(item.index),
                item.event_date,
                item.subject,
                item.title,
            ]
            for col, value in enumerate(cells):
                cell = readonly_item(value)
                if col == 0:
                    cell.setData(Qt.ItemDataRole.UserRole, item)
                self.cdz_table.setItem(row, col, cell)
            self._set_progress_row(row, item)
        self.cdz_table.blockSignals(False)
        self.cdz_table.clearSelection()
        self.selected_item = None
        self.selected_label.setText("ЦДЗ не выбрано")
        self.selected_progress_label.clear()
        self.selected_progress_label.setToolTip("")
        self._update_controls()

    def _update_progress_cells(self) -> None:
        for row, item in enumerate(self.items):
            if row < self.cdz_table.rowCount():
                self._set_progress_row(row, item)
        self._update_selected_progress()

    def on_cdz_selected(self) -> None:
        row = self.cdz_table.currentRow()
        if row < 0:
            self.selected_item = None
            self.selected_label.setText("ЦДЗ не выбрано")
        else:
            cell = self.cdz_table.item(row, 0)
            item = cell.data(Qt.ItemDataRole.UserRole) if cell else None
            self.selected_item = item
            if item:
                self.selected_label.setText(
                    f"{item.subject} — {item.title} "
                    f"({item.event_date})"
                )
        self._update_selected_progress()
        self._update_controls()

    def on_load_progress(self) -> None:
        if not self.items:
            return
        if self.worker is not None and self.worker.isRunning():
            return
        items = list(self.items)

        def job() -> tuple[Any, ...]:
            cfg, session, auth = self._prepare_session_auth()
            results: dict[tuple[int, str], dict[str, Any]] = {}
            for number, item in enumerate(items, start=1):
                key = self._item_key(item)
                print(
                    f"[{number}/{len(items)}] "
                    f"{item.subject}: {item.title}"
                )
                try:
                    summary = cdz.fetch_cdz_progress(
                        session, cfg, auth, item
                    )
                except Exception as exc:  # noqa: BLE001 - по одному ЦДЗ
                    summary = {
                        "status": "error",
                        "error": str(exc),
                        "attempts": [],
                    }
                    print(f"  ⚠ {exc}")
                results[key] = summary
            return cfg, session, auth, results

        def done(result: tuple[Any, ...]) -> None:
            cfg, session, auth, results = result
            self.cfg = cfg
            self.session = session
            self.auth = auth
            self._refresh_token_status()
            self.progress_by_key.update(results)
            self._update_progress_cells()
            loaded = sum(
                1
                for summary in results.values()
                if summary.get("status") != "error"
            )
            errors = len(results) - loaded
            message = f"Обновлены баллы: {loaded}"
            if errors:
                message += f"; ошибок: {errors}"
            self._append_log(message + ".\n")
            self.statusBar().showMessage(message)

        self._run_job("Загрузка попыток и баллов…", job, done)

    # ------------------------------------------------------------------
    # Попытки
    # ------------------------------------------------------------------

    def _set_attempt_state(
        self,
        *,
        cfg: cdz.Config | None = None,
        session: Any = None,
        auth: cdz.UchebnikSession | None = None,
        item: Any = _UNSET,
        player: Any = _UNSET,
        challenge_id: Any = _UNSET,
        save_path: Any = _UNSET,
        meta: dict[str, Any] | None = None,
        attempt: dict[str, Any] | None = None,
    ) -> None:
        if cfg is not None:
            self.cfg = cfg
        if session is not None:
            self.session = session
        if auth is not None:
            self.auth = auth
        if item is not _UNSET:
            self.item = item
        if player is not _UNSET:
            self.player = player
        if challenge_id is not _UNSET:
            self.challenge_id = str(challenge_id or "")
        if save_path is not _UNSET:
            self.save_path = save_path
        self.meta = dict(meta or {})
        self.meta.setdefault("answers", {})
        self.attempt = attempt
        self.tasks = cdz.all_tasks(attempt) if attempt else []
        self._fill_task_table()
        self._refresh_attempt_info()
        self._update_summary()
        self._update_prompt()
        self._update_controls()

    def _subject_and_title(self) -> tuple[str, str]:
        if self.item:
            return self.item.subject, self.item.title
        return (
            str(self.meta.get("subject") or ""),
            str(self.meta.get("title") or ""),
        )

    def _attempt_id(self) -> Any:
        if not self.attempt:
            return None
        return self.attempt.get("challenge_attempt_id") or self.attempt.get(
            "id"
        )

    def _refresh_attempt_info(self) -> None:
        if not self.attempt:
            self.attempt_label.setText(
                "Попытка не выбрана. Выбери ЦДЗ слева и нажми "
                "«Начать попытку» или открой сохранённую попытку."
            )
            return

        subject, title = self._subject_and_title()
        lines = []
        header = " — ".join(part for part in (subject, title) if part)
        if header:
            lines.append(header)
        lines.append(
            f"challenge_id: {self.challenge_id or '—'} · "
            f"attempt_id: {self._attempt_id() or '—'} · "
            f"заданий: {len(self.tasks)} · "
            f"отвечено: {len(self.meta.get('answers') or {})}"
        )
        if self.save_path:
            try:
                shown = self.save_path.relative_to(cdz.ROOT)
            except ValueError:
                shown = self.save_path
            lines.append(f"Файл: {shown}")
        self.attempt_label.setText("\n".join(lines))

    def on_start_attempt(self) -> None:
        item = self.selected_item
        if not item:
            QMessageBox.information(
                self, "ЦДЗ", "Сначала выбери ЦДЗ из списка."
            )
            return

        answer = QMessageBox.question(
            self,
            "Новая попытка",
            "Будет создана новая реальная попытка ЦДЗ.\n\n"
            f"Предмет: {item.subject}\n"
            f"ЦДЗ: {item.title}\n\n"
            "Продолжить?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        def job() -> tuple[Any, ...]:
            cfg = cdz.load_config()
            session = cdz.make_session(cfg.token)
            player = cdz.resolve_player_url(session, cfg, item)
            challenge_id = str(player["challenge_id"])
            auth = cdz.authenticate_uchebnik(session, cfg)
            info = cdz.get_challenge_info(session, auth, challenge_id) or {}
            attempt = cdz.start_attempt(
                session, auth, challenge_id, player
            )
            save_path = cdz.save_attempt(item, challenge_id, attempt)
            return (
                cfg,
                session,
                auth,
                item,
                player,
                challenge_id,
                attempt,
                save_path,
                info,
            )

        def done(result: tuple[Any, ...]) -> None:
            (
                cfg,
                session,
                auth,
                item,
                player,
                challenge_id,
                attempt,
                save_path,
                info,
            ) = result
            try:
                meta, attempt = cdz.load_attempt_file(save_path)
            except cdz.CdzError:
                meta = {}
            self._set_attempt_state(
                cfg=cfg,
                session=session,
                auth=auth,
                item=item,
                player=player,
                challenge_id=challenge_id,
                save_path=save_path,
                meta=meta,
                attempt=attempt,
            )
            self._refresh_token_status()
            if info:
                self._append_log(
                    f"Попытка создана: заданий "
                    f"{info.get('task_total_count', len(self.tasks))}, "
                    f"попыток уже {info.get('number_of_attempt', '?')}.\n"
                )
            self._append_log(f"Сохранено: {save_path}\n")
            self.statusBar().showMessage("Попытка создана")

        self._run_job("Создание новой попытки…", job, done)

    def on_open_attempt_file(self) -> None:
        start_dir = cdz.ROOT / "attempts"
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Открыть сохранённую попытку",
            str(start_dir if start_dir.exists() else cdz.ROOT),
            "JSON (*.json);;Все файлы (*)",
        )
        if not path:
            return
        save_path = Path(path)

        def job() -> tuple[dict[str, Any], dict[str, Any]]:
            return cdz.load_attempt_file(save_path)

        def done(result: tuple[dict[str, Any], dict[str, Any]]) -> None:
            meta, attempt = result
            challenge_id = str(meta.get("challenge_id") or "")
            if not challenge_id:
                value, ok = QInputDialog.getText(
                    self,
                    "challenge_id",
                    "В файле попытки нет challenge_id. "
                    "Введи id ЦДЗ (можно оставить пустым):",
                )
                if ok:
                    challenge_id = value.strip()
            self._set_attempt_state(
                item=None,
                player=None,
                challenge_id=challenge_id,
                save_path=save_path,
                meta=meta,
                attempt=attempt,
            )
            self._append_log(f"Открыта попытка: {save_path}\n")
            if not challenge_id:
                self._append_log(
                    "⚠ challenge_id не указан — завершение и auto "
                    "недоступны.\n"
                )
            self.statusBar().showMessage("Попытка загружена")

        self._run_job("Загрузка попытки…", job, done)

    def _prepare_session_auth(self) -> tuple[Any, Any, Any]:
        cfg = cdz.load_config()
        if (
            self.session is None
            or self.cfg is None
            or self.cfg.token != cfg.token
        ):
            session = cdz.make_session(cfg.token)
            auth = cdz.authenticate_uchebnik(session, cfg)
        else:
            session = self.session
            auth = self.auth or cdz.authenticate_uchebnik(session, cfg)
        return cfg, session, auth

    def _parse_range(self) -> tuple[set[int] | None, str | None]:
        raw = self.tasks_edit.text().strip()
        if not raw:
            return None, None
        try:
            numbers = cdz.parse_task_numbers(
                raw, len(self.tasks) if self.tasks else None
            )
        except cdz.CdzError as exc:
            return None, str(exc)
        return numbers, None

    def on_run_auto(self) -> None:
        if not self.attempt or not self.save_path:
            QMessageBox.information(
                self, "Auto", "Сначала начни или открой попытку."
            )
            return
        if not self.challenge_id:
            QMessageBox.warning(
                self,
                "Auto",
                "Неизвестен challenge_id — auto-прохождение недоступно.",
            )
            return
        range_numbers, range_error = self._parse_range()
        if range_error:
            QMessageBox.warning(self, "Диапазон заданий", range_error)
            return

        dry_run = self.dry_run_cb.isChecked()
        complete_mode = str(self.complete_combo.currentData())
        if complete_mode == "yes" and not dry_run:
            answer = QMessageBox.question(
                self,
                "Завершить попытку?",
                "Выбрано принудительное завершение (--complete yes). "
                "Попытка будет завершена, даже если не все задания "
                "решены. Продолжить?",
                QMessageBox.StandardButton.Yes
                | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return

        answers_file = self.answers_file_edit.text().strip() or None
        if answers_file and not Path(answers_file).expanduser().exists():
            QMessageBox.warning(
                self, "Файл ответов", "Указанный файл не существует."
            )
            return

        duration = float(self.duration_spin.value())
        jitter = float(self.jitter_spin.value())
        text_answers = self.text_answers_cb.isChecked()
        no_platform = self.no_platform_cb.isChecked()
        no_save_answers = self.no_save_cb.isChecked()
        reanswer = self.reanswer_cb.isChecked()
        already_answered = (
            {} if reanswer else dict(self.meta.get("answers") or {})
        )
        attempt = self.attempt
        item = self.item
        player = self.player
        save_path = self.save_path
        challenge_id = self.challenge_id
        subject, title = self._subject_and_title()

        def job() -> tuple[Any, ...]:
            cfg, session, auth = self._prepare_session_auth()
            cdz.run_auto(
                session,
                auth,
                challenge_id=challenge_id,
                attempt=attempt,
                item=item,
                player=player,
                save_path=save_path,
                already_answered=already_answered,
                answers_file=answers_file,
                dry_run=dry_run,
                complete_mode=complete_mode,
                save_answers=not dry_run and not no_save_answers,
                platform=not no_platform,
                duration_minutes=duration,
                duration_jitter_minutes=jitter,
                title_hint=title,
                subject_hint=subject,
                task_numbers=range_numbers,
                text_answers=text_answers,
            )
            meta, current_attempt = cdz.load_attempt_file(save_path)
            return cfg, session, auth, meta, current_attempt

        def done(result: tuple[Any, ...]) -> None:
            cfg, session, auth, meta, current_attempt = result
            self._set_attempt_state(
                cfg=cfg,
                session=session,
                auth=auth,
                meta=meta,
                attempt=current_attempt,
            )
            self._save_prompt(silent=True)
            self.output_tabs.setCurrentWidget(self.summary_edit)
            self.statusBar().showMessage("Auto-прохождение завершено")

        self._run_job("Auto-прохождение…", job, done)

    def on_complete_attempt(self) -> None:
        if not self.attempt or not self.challenge_id:
            QMessageBox.information(
                self,
                "Завершение",
                "Нет попытки или неизвестен challenge_id.",
            )
            return
        answer = QMessageBox.question(
            self,
            "Завершить попытку",
            "Завершить попытку и отправить её на проверку?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        challenge_id = self.challenge_id
        attempt_id = self._attempt_id()

        def job() -> tuple[Any, ...]:
            cfg, session, auth = self._prepare_session_auth()
            result = cdz.complete_attempt(session, auth, challenge_id)
            if result is None:
                raise cdz.CdzError(
                    "Не удалось завершить попытку (подробности в журнале)."
                )
            try:
                final_result = cdz.fetch_attempt_result(
                    session, auth, challenge_id, attempt_id
                )
            except Exception:
                final_result = None
            return cfg, session, auth, result, final_result

        def done(result: tuple[Any, ...]) -> None:
            cfg, session, auth, complete_result, final_result = result
            self.cfg = cfg
            self.session = session
            self.auth = auth
            self._append_log("Попытка завершена.\n")
            if final_result:
                text = capture_output(
                    lambda: cdz.print_result_summary(final_result)
                )
                if text:
                    self._append_log(text + "\n")
            self.statusBar().showMessage("Попытка завершена")

        self._run_job("Завершение попытки…", job, done)

    # ------------------------------------------------------------------
    # Задания и ручной ответ
    # ------------------------------------------------------------------

    def _answer_map(self) -> dict[str, dict[str, Any]]:
        try:
            bank = cdz.load_answer_bank(cdz.ANSWER_BANK_PATH)
        except cdz.CdzError:
            bank = {}
        answers = {str(key): value for key, value in bank.items()}
        answers.update(
            {
                str(key): value
                for key, value in (self.meta.get("answers") or {}).items()
            }
        )
        return answers

    def _render_answer(
        self, task: dict[str, Any], payload: dict[str, Any]
    ) -> str:
        text_answers = self.text_answers_cb.isChecked()
        try:
            return cdz.render_answer_payload(
                task, payload, text_answers=text_answers
            )
        except Exception:
            return json.dumps(payload, ensure_ascii=False)

    def _fill_task_table(self, select_row: int | None = None) -> None:
        current_row = (
            select_row
            if select_row is not None
            else self.task_table.currentRow()
        )
        self.task_table.blockSignals(True)
        self.task_table.setRowCount(len(self.tasks))
        answers = self._answer_map()
        for row, (_group, task) in enumerate(self.tasks):
            task_id = str(task.get("id"))
            task_type = cdz.answer_type(task)
            type_label = cdz.TYPE_LABELS.get(task_type, task_type or "—")
            question = cdz.format_question(task).replace("\n", " ")
            if len(question) > 120:
                question = question[:119] + "…"
            payload = answers.get(task_id)
            answer_text = (
                self._render_answer(task, payload)
                if payload
                else "—"
            )
            cells = [str(row + 1), type_label, question, answer_text]
            for col, value in enumerate(cells):
                cell = readonly_item(value)
                if col == 0:
                    cell.setData(Qt.ItemDataRole.UserRole, task)
                self.task_table.setItem(row, col, cell)
        self.task_table.blockSignals(False)
        if self.tasks:
            row = current_row if 0 <= current_row < len(self.tasks) else 0
            self.task_table.selectRow(row)
            self._show_task_detail(row)
        else:
            self.task_detail.clear()
            self.answer_input.clear()
            self.instruction_label.clear()
        self._update_controls()

    def on_task_selected(self) -> None:
        row = self.task_table.currentRow()
        self._show_task_detail(row)
        self._update_controls()

    def _show_task_detail(self, row: int) -> None:
        if row < 0 or row >= len(self.tasks):
            self.task_detail.clear()
            self.instruction_label.clear()
            return
        task = self.tasks[row][1]
        detail = capture_output(
            lambda: cdz.print_task(task, row + 1, len(self.tasks))
        )
        self.task_detail.setPlainText(detail)
        task_type = cdz.answer_type(task)
        self.instruction_label.setText(
            cdz.TYPE_INSTRUCTIONS.get(
                task_type, "Введи JSON-ответ вручную."
            )
        )
        payload = self._answer_map().get(str(task.get("id")))
        if payload:
            self.answer_input.setPlaceholderText(
                "Уже отправлен ответ: "
                + self._render_answer(task, payload)
            )
        else:
            self.answer_input.setPlaceholderText("Введи ответ…")

    def on_send_answer(self) -> None:
        row = self.task_table.currentRow()
        if row < 0 or row >= len(self.tasks):
            QMessageBox.information(
                self, "Ответ", "Выбери задание в таблице."
            )
            return
        task = self.tasks[row][1]
        task_id = str(task.get("id"))
        raw = self.answer_input.toPlainText().strip()
        if not raw:
            QMessageBox.information(
                self, "Ответ", "Введи ответ перед отправкой."
            )
            return

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            payload = cdz.build_answer(task, raw)
        parse_output = buffer.getvalue().strip()
        if parse_output:
            self._append_log(parse_output + "\n")
        if not payload:
            QMessageBox.warning(
                self,
                "Ответ",
                "Не удалось разобрать ответ. Проверь формат и подсказку.",
            )
            return

        if task_id in (self.meta.get("answers") or {}):
            answer = QMessageBox.question(
                self,
                "Повторный ответ",
                "На это задание ответ уже отправлялся. "
                "Отправить ещё раз?",
                QMessageBox.StandardButton.Yes
                | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return

        dry_run = self.dry_run_cb.isChecked()
        attempt_id = self._attempt_id()
        save_path = self.save_path

        def job() -> tuple[Any, ...]:
            cfg, session, auth = self._prepare_session_auth()
            ok = cdz.submit_answer(
                session,
                auth,
                task_id,
                attempt_id,
                payload,
                dry_run=dry_run,
            )
            if not ok:
                raise cdz.CdzError("Сервер не принял ответ.")
            if not dry_run and save_path is not None:
                cdz.update_saved_answers(save_path, task_id, payload)
            return cfg, session, auth

        def done(result: tuple[Any, ...]) -> None:
            cfg, session, auth = result
            self.cfg = cfg
            self.session = session
            self.auth = auth
            if not dry_run:
                self.meta.setdefault("answers", {})[task_id] = payload
                self._answer_input_clear()
                self._fill_task_table(select_row=row)
                self._refresh_attempt_info()
                self._update_summary()
                self._update_prompt()
                self._save_prompt(silent=True)
            self._append_log(
                f"Ответ на задание {row + 1} "
                + ("подготовлен (dry-run)." if dry_run else "отправлен.")
                + "\n"
            )
            self.statusBar().showMessage(
                "Dry-run: ответ не отправлен"
                if dry_run
                else "Ответ отправлен"
            )

        self._run_job("Отправка ответа…", job, done)

    def _answer_input_clear(self) -> None:
        self.answer_input.clear()

    # ------------------------------------------------------------------
    # Сводка и промт
    # ------------------------------------------------------------------

    def _update_summary(self) -> None:
        if not self.tasks:
            self.summary_edit.clear()
            return
        answers = self._answer_map()
        text_answers = self.text_answers_cb.isChecked()

        def render() -> None:
            cdz.print_first_task_summary(
                self.tasks,
                answers,
                text_answers=text_answers,
            )

        self.summary_edit.setPlainText(capture_output(render))

    def _update_prompt(self) -> None:
        if not self.tasks:
            self.current_prompt = ""
            self.prompt_edit.clear()
            self._update_controls()
            return
        range_numbers, range_error = self._parse_range()
        if range_error:
            self.current_prompt = ""
            self.prompt_edit.setPlainText(
                "Ошибка диапазона заданий: " + range_error
            )
            self._update_controls()
            return
        answers = self._answer_map()
        unresolved = [
            task
            for number, (_group, task) in enumerate(self.tasks, start=1)
            if (range_numbers is None or number in range_numbers)
            and str(task.get("id")) not in answers
        ]
        if not unresolved:
            self.current_prompt = ""
            self.prompt_edit.setPlainText(
                "Все задания в выбранном диапазоне имеют ответы."
            )
            self._update_controls()
            return
        try:
            wrong = cdz.load_wrong_answers(cdz.WRONG_ANSWERS_PATH)
        except cdz.CdzError:
            wrong = {}
        subject, title = self._subject_and_title()
        self.current_prompt = cdz.build_external_prompt(
            unresolved,
            subject=subject,
            title=title,
            wrong_answers=wrong,
        )
        self.prompt_edit.setPlainText(self.current_prompt)
        self._update_controls()

    def _save_prompt(self, *, silent: bool = False) -> Path | None:
        if not self.current_prompt:
            if not silent:
                QMessageBox.information(
                    self, "Промт", "Сейчас нет неизвестных заданий."
                )
            return None
        path = cdz.save_external_prompt(
            self.current_prompt, self.challenge_id or "cdz"
        )
        try:
            shown = path.relative_to(cdz.ROOT)
        except ValueError:
            shown = path
        if not silent:
            QMessageBox.information(
                self, "Промт сохранён", f"Файл: {shown}"
            )
        else:
            self._append_log(f"Промт сохранён: {shown}\n")
        return path

    def _on_tasks_range_changed(self, _text: str = "") -> None:
        self._update_prompt()

    def on_text_answers_changed(self, _state: int = 0) -> None:
        row = self.task_table.currentRow()
        self._fill_task_table(select_row=row if row >= 0 else None)
        self._update_summary()
        self._update_prompt()

    def on_browse_answers_file(self) -> None:
        start_dir = cdz.ROOT / "answers"
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Файл с ответами",
            str(start_dir if start_dir.exists() else cdz.ROOT),
            "JSON (*.json);;Все файлы (*)",
        )
        if path:
            self.answers_file_edit.setText(path)

    def on_copy_prompt(self) -> None:
        if not self.current_prompt:
            return
        QApplication.clipboard().setText(self.current_prompt)
        self.statusBar().showMessage("Промт скопирован в буфер обмена")

    def on_save_prompt_clicked(self) -> None:
        self._save_prompt(silent=False)

    # ------------------------------------------------------------------
    # Закрытие окна
    # ------------------------------------------------------------------

    def closeEvent(self, event: Any) -> None:
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(
                self,
                "Операция выполняется",
                "Дождись завершения текущей операции, чтобы не прервать "
                "отправку ответов.",
            )
            event.ignore()
            return
        event.accept()


def main() -> int:
    cdz.configure_console()
    cdz.setup_logging(
        "INFO",
        console=sys.stderr is not None,
    )
    app = QApplication(sys.argv)
    app.setApplicationName("CDZ Mesh")
    app.setOrganizationName("acturus1")
    app.setStyle("Fusion")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
