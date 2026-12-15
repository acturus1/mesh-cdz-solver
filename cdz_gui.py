#!/usr/bin/env python3
"""Графический интерфейс PySide6 для работы с ЦДЗ МЭШ."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import threading
import time
import traceback
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from string import Template
from typing import Any, Callable

from PySide6.QtCore import (
    QDate,
    QSettings,
    QThread,
    QTimer,
    QUrl,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QDesktopServices,
    QFont,
    QIcon,
    QPainter,
    QPalette,
    QPixmap,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

import cdz

_UNSET = object()
SETTINGS_ORG = "acturus1"
SETTINGS_APP = "CDZ-Mesh"


def ui_settings() -> QSettings:
    return QSettings(SETTINGS_ORG, SETTINGS_APP)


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


_OUTPUT_LOCAL = threading.local()


class _ThreadLocalStream(io.TextIOBase):
    """Общий stdout/stderr, который пишет в поток текущего рабочего потока."""

    def __init__(self, original: Any) -> None:
        super().__init__()
        self._original = original

    @property
    def encoding(self) -> str:
        return getattr(self._original, "encoding", "utf-8") or "utf-8"

    @property
    def errors(self) -> str:
        return getattr(self._original, "errors", "replace") or "replace"

    def write(self, text: str) -> int:
        stream = getattr(_OUTPUT_LOCAL, "stream", None)
        if stream is not None:
            return stream.write(str(text))
        if self._original is not None:
            return self._original.write(str(text))
        return len(str(text))

    def flush(self) -> None:
        stream = getattr(_OUTPUT_LOCAL, "stream", None)
        if stream is not None:
            stream.flush()
            return
        flush = getattr(self._original, "flush", None)
        if flush:
            flush()

    def isatty(self) -> bool:
        return False

    def fileno(self) -> int:
        if self._original is None:
            raise OSError("Поток не поддерживает fileno().")
        return self._original.fileno()


def install_output_router() -> None:
    """Один раз подменить sys.stdout/stderr на потокобезопасный маршрутизатор."""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if not isinstance(stream, _ThreadLocalStream):
            setattr(sys, name, _ThreadLocalStream(stream))


def _push_thread_stream(stream: io.TextIOBase) -> Any:
    install_output_router()
    previous = getattr(_OUTPUT_LOCAL, "stream", None)
    _OUTPUT_LOCAL.stream = stream
    return previous


def _pop_thread_stream(previous: Any) -> None:
    if previous is None:
        try:
            del _OUTPUT_LOCAL.stream
        except AttributeError:
            pass
    else:
        _OUTPUT_LOCAL.stream = previous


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
        previous = _push_thread_stream(stream)
        try:
            result = self._func()
        except Exception as exc:  # noqa: BLE001 - показываем пользователю
            self.failed.emit(str(exc), traceback.format_exc())
        else:
            self.succeeded.emit(result)
        finally:
            _pop_thread_stream(previous)


class ProcessThread(QThread):
    """Один процесс автопрохождения со своим журналом и этапом."""

    output = Signal(str)
    stage = Signal(str)
    succeeded = Signal(object)
    failed = Signal(str, str)

    def __init__(
        self,
        func: Callable[[Callable[[str], None]], Any],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._func = func

    def run(self) -> None:
        stream = EmittingStream(self.output)
        previous = _push_thread_stream(stream)
        try:
            result = self._func(self.stage.emit)
        except Exception as exc:  # noqa: BLE001 - показываем пользователю
            self.failed.emit(str(exc), traceback.format_exc())
        else:
            self.succeeded.emit(result)
        finally:
            _pop_thread_stream(previous)


def capture_output(func: Callable[[], None]) -> str:
    """Перехватить print из функций cdz.py и вернуть строку."""
    buffer = io.StringIO()
    previous = _push_thread_stream(buffer)
    try:
        func()
    finally:
        _pop_thread_stream(previous)
    return buffer.getvalue().rstrip()


LIGHT_COLORS = {
    "bg": "#f2f5fa",
    "card": "#ffffff",
    "input": "#ffffff",
    "text": "#1b2436",
    "muted": "#68738a",
    "border": "#dde3ee",
    "border_strong": "#c9d2e2",
    "header": "#eef2f9",
    "alt": "#f8faff",
    "selection": "#dce8ff",
    "accent": "#2563eb",
    "accent_hover": "#1d4ed8",
    "accent_pressed": "#1e40af",
    "accent_soft": "#eaf1ff",
    "disabled": "#9aa4b4",
    "disabled_bg": "#f3f5f8",
    "success": "#1b7f3a",
    "warning": "#b26a00",
    "danger": "#b3261e",
    "danger_soft": "#fdeceb",
    "log_bg": "#fbfcff",
    "scroll": "#c7d0df",
}

DARK_COLORS = {
    "bg": "#101827",
    "card": "#1a2435",
    "input": "#121b2a",
    "text": "#e8edf7",
    "muted": "#9aa6bd",
    "border": "#2b3850",
    "border_strong": "#3a4a66",
    "header": "#222e43",
    "alt": "#1a2332",
    "selection": "#2b4a7a",
    "accent": "#5b8cff",
    "accent_hover": "#78a1ff",
    "accent_pressed": "#3f6fe0",
    "accent_soft": "#22345a",
    "disabled": "#6b7890",
    "disabled_bg": "#202a3b",
    "success": "#4ade80",
    "warning": "#fbbf24",
    "danger": "#f87171",
    "danger_soft": "#3a2228",
    "log_bg": "#0f1726",
    "scroll": "#3a4a66",
}


def theme_colors(theme: str) -> dict[str, str]:
    return DARK_COLORS if theme == "dark" else LIGHT_COLORS


def build_app_palette(theme: str) -> QPalette:
    """Согласовать нативные элементы (галочки, календарь) с темой."""
    colors = theme_colors(theme)
    palette = QPalette()
    roles = {
        QPalette.ColorRole.Window: colors["bg"],
        QPalette.ColorRole.WindowText: colors["text"],
        QPalette.ColorRole.Base: colors["input"],
        QPalette.ColorRole.AlternateBase: colors["alt"],
        QPalette.ColorRole.Text: colors["text"],
        QPalette.ColorRole.Button: colors["card"],
        QPalette.ColorRole.ButtonText: colors["text"],
        QPalette.ColorRole.ToolTipBase: colors["card"],
        QPalette.ColorRole.ToolTipText: colors["text"],
        QPalette.ColorRole.Highlight: colors["accent"],
        QPalette.ColorRole.HighlightedText: "#ffffff",
        QPalette.ColorRole.Link: colors["accent"],
        QPalette.ColorRole.BrightText: "#ffffff",
        QPalette.ColorRole.Mid: colors["border"],
        QPalette.ColorRole.Midlight: colors["border"],
        QPalette.ColorRole.Dark: colors["border_strong"],
        QPalette.ColorRole.Light: colors["card"],
        QPalette.ColorRole.Shadow: colors["border"],
    }
    for role, color in roles.items():
        palette.setColor(role, QColor(color))
    if hasattr(QPalette.ColorRole, "PlaceholderText"):
        palette.setColor(
            QPalette.ColorRole.PlaceholderText,
            QColor(colors["muted"]),
        )
    for role in (
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
    ):
        palette.setColor(
            QPalette.ColorGroup.Disabled, role, QColor(colors["disabled"])
        )
    palette.setColor(
        QPalette.ColorGroup.Disabled,
        QPalette.ColorRole.Base,
        QColor(colors["disabled_bg"]),
    )
    palette.setColor(
        QPalette.ColorGroup.Disabled,
        QPalette.ColorRole.Button,
        QColor(colors["disabled_bg"]),
    )
    return palette


_QSS_TEMPLATE = """\
QWidget { color: $text; }
QMainWindow, QWidget#Central { background: $bg; }
QFrame#Header, QFrame#Card {
    background: $card;
    border: 1px solid $border;
    border-radius: 14px;
}
QLabel#AppTitle { font-size: 21pt; font-weight: 700; color: $text; }
QLabel#AppSubtitle { color: $muted; font-size: 9pt; }
QLabel#CardTitle { font-size: 12pt; font-weight: 700; color: $text; }
QLabel#Hint { color: $muted; }
QLabel#TokenChip { padding: 6px 12px; border-radius: 9px; font-weight: 600; }
QGroupBox {
    background: $card;
    border: 1px solid $border;
    border-radius: 12px;
    margin-top: 15px;
    padding: 15px 12px 12px 12px;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 14px;
    padding: 0 6px;
    color: $muted;
    background: $card;
}
QPushButton {
    background: $card;
    color: $text;
    border: 1px solid $border_strong;
    border-radius: 8px;
    padding: 7px 13px;
    min-height: 18px;
}
QPushButton:hover { border-color: $accent; background: $accent_soft; }
QPushButton:pressed { background: $selection; }
QPushButton:disabled {
    color: $disabled;
    background: $disabled_bg;
    border-color: $border;
}
QPushButton#PrimaryButton, QPushButton#PrimaryButton:enabled {
    background: $accent;
    border-color: $accent;
    color: #ffffff;
    font-weight: 600;
}
QPushButton#PrimaryButton:hover {
    background: $accent_hover;
    border-color: $accent_hover;
}
QPushButton#PrimaryButton:pressed { background: $accent_pressed; }
QPushButton#PrimaryButton:disabled {
    background: $disabled_bg;
    border-color: $border;
    color: $disabled;
}
QPushButton#DangerButton { color: $danger; border-color: $danger; }
QPushButton#DangerButton:hover { background: $danger_soft; }
QPushButton#FinishButton {
    color: $danger;
    border: 2px solid $danger;
    font-weight: 700;
}
QPushButton#FinishButton:hover { background: $danger_soft; }
QPushButton#FinishButton:disabled {
    color: $disabled;
    border: 2px solid $border;
    background: $disabled_bg;
}
QPushButton:checked {
    background: $accent_soft;
    border-color: $accent;
    color: $accent;
}
QFrame#Separator {
    background: $border;
    border: none;
    max-height: 1px;
}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateEdit {
    background: $input;
    color: $text;
    border: 1px solid $border_strong;
    border-radius: 7px;
    padding: 6px 9px;
    selection-background-color: $accent;
    selection-color: #ffffff;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus,
QDoubleSpinBox:focus, QDateEdit:focus { border-color: $accent; }
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView {
    background: $card;
    color: $text;
    border: 1px solid $border_strong;
    selection-background-color: $selection;
    selection-color: $text;
}
QCheckBox { spacing: 7px; }
QTableWidget {
    background: $card;
    alternate-background-color: $alt;
    border: 1px solid $border;
    border-radius: 10px;
    gridline-color: transparent;
    selection-background-color: $selection;
    selection-color: $text;
}
QTableWidget::item { padding: 4px 7px; border: none; }
QTableWidget::item:selected { background: $selection; color: $text; }
QHeaderView::section {
    background: $header;
    color: $muted;
    padding: 7px 8px;
    border: none;
    border-bottom: 1px solid $border;
    font-weight: 600;
}
QHeaderView::section:vertical { border-right: 1px solid $border; }
QTableCornerButton::section { background: $header; border: none; }
QTabWidget::pane {
    background: $card;
    border: 1px solid $border;
    border-radius: 10px;
    top: -1px;
}
QTabBar::tab {
    background: transparent;
    color: $muted;
    padding: 8px 16px;
    margin-right: 3px;
    border: 1px solid transparent;
    border-bottom: none;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
}
QTabBar::tab:hover { color: $text; background: $accent_soft; }
QTabBar::tab:selected {
    background: $card;
    color: $accent;
    border-color: $border;
    border-bottom-color: $card;
    font-weight: 600;
}
QPlainTextEdit, QTextEdit {
    background: $log_bg;
    color: $text;
    border: 1px solid $border;
    border-radius: 8px;
    padding: 6px;
    selection-background-color: $accent;
    selection-color: #ffffff;
}
QProgressBar {
    background: $disabled_bg;
    border: 1px solid $border;
    border-radius: 6px;
    text-align: center;
    color: $text;
}
QProgressBar::chunk { background: $accent; border-radius: 5px; }
QStatusBar {
    background: $card;
    color: $muted;
    border-top: 1px solid $border;
}
QStatusBar QLabel { color: $muted; }
QSplitter::handle { background: transparent; }
QSplitter::handle:horizontal { width: 8px; }
QSplitter::handle:vertical { height: 8px; }
QScrollBar:vertical {
    background: transparent;
    width: 10px;
    margin: 4px 2px;
}
QScrollBar::handle:vertical {
    background: $scroll;
    border-radius: 4px;
    min-height: 24px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar:horizontal {
    background: transparent;
    height: 10px;
    margin: 2px 4px;
}
QScrollBar::handle:horizontal {
    background: $scroll;
    border-radius: 4px;
    min-width: 24px;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QToolTip {
    background: $card;
    color: $text;
    border: 1px solid $border_strong;
    padding: 5px;
}
QDialog { background: $bg; }
"""


def render_stylesheet(theme: str) -> str:
    return Template(_QSS_TEMPLATE).substitute(theme_colors(theme))


@dataclass
class ProcessJob:
    job_id: int
    item: cdz.CdzItem
    options: dict[str, Any]
    status: str = "queued"
    stage: str = "В очереди"
    log: str = ""
    error: str = ""
    save_path: Path | None = None
    challenge_id: str = ""
    attempt_id: Any = None
    started_at: float | None = None
    finished_at: float | None = None
    result: dict[str, Any] = field(default_factory=dict)

    @property
    def title(self) -> str:
        return f"{self.item.subject} — {self.item.title}"


def process_job_mode_text(job: ProcessJob) -> str:
    if job.options.get("manual_start"):
        return "Ручная попытка"
    if job.options.get("dry_run"):
        base = "Dry-run"
    else:
        mode = str(job.options.get("complete_mode") or "auto")
        base = f"Авто · {mode}"
    if isinstance(job.options.get("existing_attempt"), dict):
        return f"{base} · текущая попытка"
    return base


def process_status_text(
    job: ProcessJob, colors: dict[str, str]
) -> tuple[str, str]:
    if job.status == "queued":
        return "В очереди", colors["muted"]
    if job.status == "running":
        return "Выполняется", colors["accent"]
    if job.status == "done":
        return "Готово", colors["success"]
    if job.status == "error":
        return "Ошибка", colors["danger"]
    if job.status == "cancelled":
        return "Отменён", colors["muted"]
    return job.status, colors["muted"]


def format_elapsed(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def build_app_icon() -> QIcon:
    """Нарисовать простую иконку приложения и трея без файлов ресурсов."""
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#2563eb"))
    painter.drawRoundedRect(4, 4, 56, 56, 16, 16)
    painter.setPen(QColor("#ffffff"))
    font = QFont()
    font.setBold(True)
    font.setPixelSize(34)
    painter.setFont(font)
    painter.drawText(
        pixmap.rect(), Qt.AlignmentFlag.AlignCenter, "Ц"
    )
    painter.end()
    return QIcon(pixmap)


class ProcessWindow(QMainWindow):
    """Отдельное окно одного фонового ЦДЗ."""

    open_attempt_requested = Signal(int)
    retry_requested = Signal(int)
    cancel_requested = Signal(int)
    show_main_requested = Signal()

    def __init__(
        self, job: ProcessJob, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.job = job
        self.job_id = job.job_id
        self.setMinimumSize(680, 500)
        self.resize(860, 620)
        self.setWindowIcon(build_app_icon())

        central = QWidget(self)
        central.setObjectName("Central")
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        header = QFrame()
        header.setObjectName("Header")
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(16, 12, 16, 12)
        header_layout.setSpacing(4)

        top_row = QHBoxLayout()
        self.title_label = QLabel("")
        self.title_label.setObjectName("CardTitle")
        self.title_label.setWordWrap(True)
        top_row.addWidget(self.title_label, 1)
        self.status_label = QLabel("")
        self.status_label.setObjectName("TokenChip")
        top_row.addWidget(self.status_label)
        header_layout.addLayout(top_row)

        self.meta_label = QLabel("")
        self.meta_label.setObjectName("Hint")
        self.meta_label.setWordWrap(True)
        header_layout.addWidget(self.meta_label)

        self.stage_label = QLabel("")
        self.stage_label.setWordWrap(True)
        header_layout.addWidget(self.stage_label)
        layout.addWidget(header)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setFixedHeight(10)
        layout.addWidget(self.progress)

        self.log_edit = QPlainTextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setFont(QFont("monospace", 9))
        self.log_edit.setPlaceholderText("Журнал фоновой задачи…")
        layout.addWidget(self.log_edit, 1)

        buttons = QHBoxLayout()
        self.open_attempt_btn = QPushButton("Открыть попытку")
        self.open_attempt_btn.setObjectName("PrimaryButton")
        self.open_attempt_btn.clicked.connect(
            lambda: self.open_attempt_requested.emit(self.job_id)
        )
        buttons.addWidget(self.open_attempt_btn)
        self.retry_btn = QPushButton("Повторить")
        self.retry_btn.clicked.connect(
            lambda: self.retry_requested.emit(self.job_id)
        )
        buttons.addWidget(self.retry_btn)
        self.cancel_btn = QPushButton("Убрать из очереди")
        self.cancel_btn.clicked.connect(
            lambda: self.cancel_requested.emit(self.job_id)
        )
        buttons.addWidget(self.cancel_btn)
        self.main_btn = QPushButton("Главное окно")
        self.main_btn.clicked.connect(self.show_main_requested.emit)
        buttons.addWidget(self.main_btn)
        buttons.addStretch(1)
        self.hide_btn = QPushButton("Скрыть окно")
        self.hide_btn.setToolTip(
            "Задача останется в фоне и не пропадёт из колонки «Трей»."
        )
        self.hide_btn.clicked.connect(self.hide)
        buttons.addWidget(self.hide_btn)
        layout.addLayout(buttons)

        self.elapsed_timer = QTimer(self)
        self.elapsed_timer.setInterval(1000)
        self.elapsed_timer.timeout.connect(self._update_elapsed_label)
        self.refresh(job)

    def append_log(self, text: str) -> None:
        if not text:
            return
        cursor = self.log_edit.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.log_edit.setTextCursor(cursor)
        self.log_edit.insertPlainText(text)
        self.log_edit.ensureCursorVisible()

    def set_log(self, text: str) -> None:
        if self.log_edit.toPlainText() == text:
            return
        self.log_edit.setPlainText(text)
        cursor = self.log_edit.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.log_edit.setTextCursor(cursor)
        self.log_edit.ensureCursorVisible()

    def _update_elapsed_label(self) -> None:
        job = self.job
        meta = f"Режим: {process_job_mode_text(job)}"
        if job.started_at is not None:
            end = job.finished_at or time.monotonic()
            meta += f" · Время: {format_elapsed(end - job.started_at)}"
        self.meta_label.setText(meta)

    def refresh(
        self,
        job: ProcessJob | None = None,
        colors: dict[str, str] | None = None,
    ) -> None:
        if job is not None:
            self.job = job
            self.job_id = job.job_id
        job = self.job
        colors = colors or LIGHT_COLORS
        self.setWindowTitle(
            f"ЦДЗ · {job.item.subject} — {job.item.title}"
        )
        self.title_label.setText(job.title)
        status_text, status_color = process_status_text(job, colors)
        self.status_label.setText(status_text)
        self.status_label.setStyleSheet(
            f"color: {status_color}; background: {colors['accent_soft']}; "
            f"border: 1px solid {colors['border_strong']}; "
            "border-radius: 9px; padding: 6px 12px; font-weight: 700;"
        )
        stage = job.stage or ""
        if job.status == "error" and job.error:
            stage = f"Ошибка: {job.error}"
        self.stage_label.setText(stage)
        stage_color = (
            colors["danger"] if job.status == "error" else colors["muted"]
        )
        self.stage_label.setStyleSheet(f"color: {stage_color};")
        self._update_elapsed_label()

        current = self.log_edit.toPlainText()
        if job.log != current:
            if job.log.startswith(current):
                self.append_log(job.log[len(current):])
            else:
                self.set_log(job.log)

        self.open_attempt_btn.setEnabled(
            job.save_path is not None and job.save_path.exists()
        )
        if job.save_path is not None:
            self.open_attempt_btn.setToolTip(str(job.save_path))
        else:
            self.open_attempt_btn.setToolTip(
                "Сохранённой попытки пока нет (Dry-run или ошибка)."
            )
        finished = job.status in {"done", "error", "cancelled"}
        self.retry_btn.setVisible(finished)
        self.retry_btn.setEnabled(finished)
        self.cancel_btn.setVisible(job.status == "queued")
        self.cancel_btn.setEnabled(job.status == "queued")
        self.progress.setVisible(job.status in {"queued", "running"})
        if job.status in {"queued", "running"}:
            if not self.elapsed_timer.isActive():
                self.elapsed_timer.start()
        else:
            self.elapsed_timer.stop()

    def closeEvent(self, event: Any) -> None:
        # Окно можно закрыть, а задача продолжит работу в фоне.
        event.ignore()
        self.hide()


def qdate_to_date(value: QDate) -> date:
    return date(value.year(), value.month(), value.day())


def readonly_item(text: str) -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    item.setFlags(
        Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled
    )
    return item


class SettingsDialog(QDialog):
    """Токен, внешний вид и параметры фоновых процессов."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Настройки")
        self.setMinimumWidth(640)
        self.setModal(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)

        title = QLabel("Настройки")
        title.setObjectName("AppTitle")
        layout.addWidget(title)
        subtitle = QLabel(
            "Всё можно изменить позже. Токен хранится в .env рядом с "
            "приложением."
        )
        subtitle.setObjectName("Hint")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        token_group = QGroupBox("Доступ к МЭШ")
        token_layout = QVBoxLayout(token_group)
        token_form = QFormLayout()
        token_form.setContentsMargins(0, 0, 0, 0)

        self.token_edit = QLineEdit(cdz.get_env("MESH_TOKEN") or "")
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.token_edit.setPlaceholderText("cookie aupd_token")
        self.token_edit.textChanged.connect(self._update_token_info)
        token_form.addRow("MESH_TOKEN:", self.token_edit)

        self.refresh_edit = QLineEdit(cdz.get_env("MESH_REFRESH_TOKEN") or "")
        self.refresh_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.refresh_edit.setPlaceholderText(
            "cookie aupd_refresh_token — необязательно"
        )
        token_form.addRow("MESH_REFRESH_TOKEN:", self.refresh_edit)
        token_layout.addLayout(token_form)

        self.token_info = QLabel("")
        self.token_info.setObjectName("Hint")
        self.token_info.setWordWrap(True)
        token_layout.addWidget(self.token_info)

        token_buttons = QHBoxLayout()
        self.show_token_cb = QCheckBox("Показать токены")
        self.show_token_cb.stateChanged.connect(self._toggle_token_echo)
        token_buttons.addWidget(self.show_token_cb)
        token_buttons.addStretch(1)
        self.token_link_btn = QPushButton("Открыть ссылку для токена")
        self.token_link_btn.clicked.connect(self.open_token_link)
        token_buttons.addWidget(self.token_link_btn)
        token_layout.addLayout(token_buttons)

        token_hint = QLabel(
            "Открой ссылку, войди в МЭШ и скопируй cookie aupd_token "
            "(и aupd_refresh_token для автообновления). PROFILE_ID и "
            "PERSON_ID определятся сами."
        )
        token_hint.setObjectName("Hint")
        token_hint.setWordWrap(True)
        token_layout.addWidget(token_hint)
        layout.addWidget(token_group)

        appearance_group = QGroupBox("Интерфейс")
        appearance_form = QFormLayout(appearance_group)
        appearance_form.setContentsMargins(0, 0, 0, 0)

        settings = ui_settings()
        self.theme_combo = QComboBox()
        self.theme_combo.addItem("Светлая", "light")
        self.theme_combo.addItem("Тёмная", "dark")
        theme = str(settings.value("appearance/theme", "light"))
        index = self.theme_combo.findData(theme)
        self.theme_combo.setCurrentIndex(index if index >= 0 else 0)
        self.theme_combo.currentIndexChanged.connect(
            self._update_token_info
        )
        appearance_form.addRow("Тема:", self.theme_combo)

        self.font_combo = QComboBox()
        self.font_combo.addItem("Обычный", 1.0)
        self.font_combo.addItem("Крупный", 1.15)
        self.font_combo.addItem("Очень крупный", 1.3)
        try:
            scale = float(settings.value("appearance/font_scale", 1.0))
        except (TypeError, ValueError):
            scale = 1.0
        index = self.font_combo.findData(scale)
        self.font_combo.setCurrentIndex(index if index >= 0 else 0)
        appearance_form.addRow("Размер шрифта:", self.font_combo)

        self.simple_mode_cb = QCheckBox(
            "Простой режим — только главные действия и подсказки"
        )
        self.simple_mode_cb.setChecked(
            settings.value("appearance/simple_mode", True, type=bool)
        )
        appearance_form.addRow("", self.simple_mode_cb)
        layout.addWidget(appearance_group)

        process_group = QGroupBox("Фоновые задачи")
        process_form = QFormLayout(process_group)
        process_form.setContentsMargins(0, 0, 0, 0)

        self.parallel_spin = QSpinBox()
        self.parallel_spin.setRange(1, 4)
        self.parallel_spin.setSuffix(" одновременно")
        try:
            parallel = int(settings.value("processes/max_parallel", 2))
        except (TypeError, ValueError):
            parallel = 2
        self.parallel_spin.setValue(min(4, max(1, parallel)))
        process_form.addRow("Параллельные ЦДЗ:", self.parallel_spin)

        self.auto_progress_cb = QCheckBox(
            "Автоматически загружать попытки и баллы после списка"
        )
        self.auto_progress_cb.setChecked(
            settings.value("behavior/auto_progress", True, type=bool)
        )
        process_form.addRow("", self.auto_progress_cb)
        layout.addWidget(process_group)

        data_group = QGroupBox("Данные")
        data_layout = QVBoxLayout(data_group)
        path_label = QLabel(str(cdz.ROOT))
        path_label.setWordWrap(True)
        path_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        data_layout.addWidget(path_label)
        data_buttons = QHBoxLayout()
        open_data_btn = QPushButton("Открыть папку данных")
        open_data_btn.clicked.connect(self.open_data_folder)
        data_buttons.addWidget(open_data_btn)
        data_buttons.addStretch(1)
        data_layout.addLayout(data_buttons)
        data_hint = QLabel(
            "Здесь лежат .env, answers/, attempts/ и logs/. "
            "При переносе приложения скопируй эту папку целиком."
        )
        data_hint.setObjectName("Hint")
        data_hint.setWordWrap(True)
        data_layout.addWidget(data_hint)
        layout.addWidget(data_group)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        save_button = buttons.button(QDialogButtonBox.StandardButton.Save)
        if save_button is not None:
            save_button.setText("Сохранить")
            save_button.setObjectName("PrimaryButton")
        cancel_button = buttons.button(
            QDialogButtonBox.StandardButton.Cancel
        )
        if cancel_button is not None:
            cancel_button.setText("Отмена")
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._update_token_info()

    @staticmethod
    def _clean_token(value: str) -> str:
        value = value.strip()
        if value.lower().startswith("bearer "):
            value = value[7:].strip()
        return value

    def _selected_theme(self) -> str:
        if hasattr(self, "theme_combo"):
            theme = str(self.theme_combo.currentData() or "light")
            if theme in {"light", "dark"}:
                return theme
        return "light"

    def _token_status_text(self, token: str) -> tuple[str, str]:
        colors = theme_colors(self._selected_theme())
        if not token:
            return (
                "Токен не указан — приложение не сможет работать.",
                colors["danger"],
            )
        seconds = cdz.token_seconds_left(token)
        if seconds is None:
            return (
                "Токен задан, но срок действия определить не удалось.",
                colors["warning"],
            )
        if seconds <= 0:
            return (
                "Токен истёк "
                f"({cdz.token_expiry_text(token)}). Получи новый.",
                colors["danger"],
            )
        return (
            "Токен действует до " + cdz.token_expiry_text(token),
            colors["success"],
        )

    def _update_token_info(self) -> None:
        token = self._clean_token(self.token_edit.text())
        text, color = self._token_status_text(token)
        self.token_info.setText(text)
        self.token_info.setStyleSheet(f"color: {color};")

    def _toggle_token_echo(self, state: int) -> None:
        mode = (
            QLineEdit.EchoMode.Normal
            if state == Qt.CheckState.Checked.value
            else QLineEdit.EchoMode.Password
        )
        self.token_edit.setEchoMode(mode)
        self.refresh_edit.setEchoMode(mode)

    def open_token_link(self) -> None:
        QDesktopServices.openUrl(QUrl(cdz.MESH_REFRESH_LINK))

    def open_data_folder(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(cdz.ROOT)))

    def _on_save(self) -> None:
        token = self._clean_token(self.token_edit.text())
        refresh = self._clean_token(self.refresh_edit.text())
        old_token = cdz.get_env("MESH_TOKEN") or ""
        old_refresh = cdz.get_env("MESH_REFRESH_TOKEN") or ""

        updates: dict[str, str] = {}
        if token != old_token:
            updates["MESH_TOKEN"] = token
        if refresh != old_refresh:
            updates["MESH_REFRESH_TOKEN"] = refresh

        if not token and not refresh:
            answer = QMessageBox.question(
                self,
                "Токен",
                "Токен не указан. Сохранить настройки без токена?",
                QMessageBox.StandardButton.Yes
                | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return

        if updates:
            try:
                cdz.update_env_file(updates)
            except OSError as exc:
                QMessageBox.critical(
                    self,
                    "Настройки",
                    f"Не удалось сохранить .env:\n{exc}\n\n"
                    "Возможно, папка с приложением доступна только для "
                    "чтения. Перенеси приложение в папку, куда можно "
                    "записывать файлы.",
                )
                return
            for key, value in updates.items():
                os.environ[key] = value

        settings = ui_settings()
        settings.setValue(
            "appearance/theme", str(self.theme_combo.currentData())
        )
        settings.setValue(
            "appearance/font_scale",
            float(self.font_combo.currentData()),
        )
        settings.setValue(
            "appearance/simple_mode", self.simple_mode_cb.isChecked()
        )
        settings.setValue(
            "processes/max_parallel", int(self.parallel_spin.value())
        )
        settings.setValue(
            "behavior/auto_progress", self.auto_progress_cb.isChecked()
        )
        settings.sync()
        self.accept()


# ---------------------------------------------------------------------------
# Главное окно
# ---------------------------------------------------------------------------


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        install_output_router()
        self.setWindowTitle(f"ЦДЗ МЭШ — помощник {cdz.__version__}")
        self.setMinimumSize(1180, 760)
        self.resize(1520, 980)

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
        self.simple_mode = True
        self.quitting = False
        self._hidden_to_tray = False
        self.app_icon = build_app_icon()
        self.setWindowIcon(self.app_icon)

        self.process_jobs: list[ProcessJob] = []
        self.process_threads: dict[int, ProcessThread] = {}
        self.process_windows: dict[int, ProcessWindow] = {}
        self.process_seq = 0
        self.tray: QSystemTrayIcon | None = None
        self.tray_menu: QMenu | None = None
        self._load_ui_settings()

        self._build_ui()
        self._init_tray()
        self._apply_appearance()
        self._apply_mode_visibility()
        self._refresh_token_status()
        self._refresh_process_ui()
        self._update_controls()

        self.progress_timer = QTimer(self)
        self.progress_timer.setSingleShot(True)
        self.progress_timer.timeout.connect(self._maybe_refresh_progress)
        self.tray_timer = QTimer(self)
        self.tray_timer.setInterval(1000)
        self.tray_timer.timeout.connect(self._update_tray_times)
        self.tray_timer.start()

    def _load_ui_settings(self) -> None:
        settings = ui_settings()
        theme = str(settings.value("appearance/theme", "light"))
        self.theme = theme if theme in {"light", "dark"} else "light"
        try:
            self.font_scale = float(
                settings.value("appearance/font_scale", 1.0)
            )
        except (TypeError, ValueError):
            self.font_scale = 1.0
        self.font_scale = min(1.5, max(0.85, self.font_scale))
        self.simple_mode = settings.value(
            "appearance/simple_mode", True, type=bool
        )
        try:
            self.max_parallel = int(
                settings.value("processes/max_parallel", 2)
            )
        except (TypeError, ValueError):
            self.max_parallel = 2
        self.max_parallel = min(4, max(1, self.max_parallel))
        self.auto_progress = settings.value(
            "behavior/auto_progress", True, type=bool
        )
        self.colors = theme_colors(self.theme)

    def _apply_appearance(self) -> None:
        app = QApplication.instance()
        if app is not None:
            font = app.font()
            font.setPointSizeF(max(8.0, 10.0 * self.font_scale))
            app.setFont(font)
            app.setPalette(build_app_palette(self.theme))
            app.setStyleSheet(render_stylesheet(self.theme))
        self.colors = theme_colors(self.theme)
        self._refresh_token_status()
        for job_id in list(getattr(self, "process_windows", {})):
            job = self._job_by_id(job_id)
            if job is not None:
                self.process_windows[job_id].refresh(job, self.colors)

    # ------------------------------------------------------------------
    # Построение интерфейса
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        central = QWidget(self)
        central.setObjectName("Central")
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(14, 14, 14, 14)
        main_layout.setSpacing(12)

        # Шапка приложения.
        header = QFrame()
        header.setObjectName("Header")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(18, 12, 14, 12)
        header_layout.setSpacing(10)

        title_box = QVBoxLayout()
        title_box.setSpacing(1)
        app_title = QLabel("ЦДЗ МЭШ")
        app_title.setObjectName("AppTitle")
        app_subtitle = QLabel(
            f"Помощник по домашним заданиям · версия {cdz.__version__}"
        )
        app_subtitle.setObjectName("AppSubtitle")
        title_box.addWidget(app_title)
        title_box.addWidget(app_subtitle)
        header_layout.addLayout(title_box)
        header_layout.addStretch(1)

        self.token_label = QLabel("Проверяю токен…")
        self.token_label.setObjectName("TokenChip")
        self.token_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.token_label.setMinimumWidth(260)
        header_layout.addWidget(self.token_label)

        self.check_token_btn = QPushButton("Проверить")
        self.check_token_btn.setToolTip(
            "Проверить токен и определить profile_id"
        )
        self.check_token_btn.clicked.connect(self.on_check_token)
        header_layout.addWidget(self.check_token_btn)

        self.token_link_btn = QPushButton("Ссылка для токена")
        self.token_link_btn.clicked.connect(self.open_token_link)
        header_layout.addWidget(self.token_link_btn)

        self.simple_mode_btn = QPushButton("Простой режим")
        self.simple_mode_btn.setCheckable(True)
        self.simple_mode_btn.setChecked(self.simple_mode)
        self.simple_mode_btn.setToolTip(
            "Простой режим: только главные действия и подсказки.\n"
            "Нажми, чтобы показать расширенные настройки."
        )
        self.simple_mode_btn.toggled.connect(self.on_simple_mode_toggled)
        header_layout.addWidget(self.simple_mode_btn)

        self.settings_btn = QPushButton("Настройки")
        self.settings_btn.setObjectName("PrimaryButton")
        self.settings_btn.clicked.connect(self.on_open_settings)
        header_layout.addWidget(self.settings_btn)
        main_layout.addWidget(header)

        # Основная рабочая область: слева список/управление/вкладки,
        # справа колонка «Трей» со всеми запущенными попытками.
        workspace_splitter = QSplitter(Qt.Orientation.Horizontal)
        main_layout.addWidget(workspace_splitter, 1)

        vertical_splitter = QSplitter(Qt.Orientation.Vertical)
        workspace_splitter.addWidget(vertical_splitter)

        top_splitter = QSplitter(Qt.Orientation.Horizontal)
        vertical_splitter.addWidget(top_splitter)

        # --- Левая панель: список ЦДЗ ---
        left_card = QFrame()
        left_card.setObjectName("Card")
        left_layout = QVBoxLayout(left_card)
        left_layout.setContentsMargins(14, 12, 14, 12)
        left_layout.setSpacing(9)

        left_title_row = QHBoxLayout()
        left_title = QLabel("Домашние задания")
        left_title.setObjectName("CardTitle")
        left_title_row.addWidget(left_title)
        left_title_row.addStretch(1)
        self.list_count_label = QLabel("")
        self.list_count_label.setObjectName("Hint")
        left_title_row.addWidget(self.list_count_label)
        left_layout.addLayout(left_title_row)

        period_row = QHBoxLayout()
        period_row.setSpacing(6)
        period_row.addWidget(QLabel("Период:"))
        self.date_from = QDateEdit()
        self.date_from.setCalendarPopup(True)
        self.date_from.setDisplayFormat("yyyy-MM-dd")
        self.date_from.setDate(QDate.currentDate().addDays(-14))
        self.date_to = QDateEdit()
        self.date_to.setCalendarPopup(True)
        self.date_to.setDisplayFormat("yyyy-MM-dd")
        self.date_to.setDate(QDate.currentDate().addDays(7))
        period_row.addWidget(self.date_from)
        period_row.addWidget(QLabel("—"))
        period_row.addWidget(self.date_to)
        period_row.addStretch(1)
        self.show_list_btn = QPushButton("Показать ЦДЗ")
        self.show_list_btn.setObjectName("PrimaryButton")
        self.show_list_btn.clicked.connect(self.on_show_list)
        period_row.addWidget(self.show_list_btn)
        left_layout.addLayout(period_row)

        self.cdz_table = QTableWidget(0, 7)
        self.cdz_table.setHorizontalHeaderLabels(
            ["№", "Дата", "Предмет", "ЦДЗ", "Попытки", "Баллы", "Статус"]
        )
        self.cdz_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.cdz_table.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self.cdz_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.cdz_table.setAlternatingRowColors(True)
        self.cdz_table.verticalHeader().setVisible(False)
        self.cdz_table.verticalHeader().setDefaultSectionSize(28)
        header = self.cdz_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        self.cdz_table.setColumnWidth(2, 180)
        self.cdz_table.setColumnWidth(4, 88)
        self.cdz_table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.cdz_table.itemSelectionChanged.connect(self.on_cdz_selected)
        left_layout.addWidget(self.cdz_table, 1)

        self.selected_label = QLabel("ЦДЗ не выбрано")
        self.selected_label.setWordWrap(True)
        self.selected_label.setStyleSheet("font-weight: 600;")
        left_layout.addWidget(self.selected_label)

        self.selected_progress_label = QLabel("")
        self.selected_progress_label.setObjectName("Hint")
        self.selected_progress_label.setWordWrap(True)
        self.selected_progress_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        left_layout.addWidget(self.selected_progress_label)

        left_buttons = QHBoxLayout()
        self.start_attempt_btn = QPushButton("Начать вручную")
        self.start_attempt_btn.setObjectName("PrimaryButton")
        self.start_attempt_btn.setToolTip(
            "Создать новую попытку: она сразу появится в колонке «Трей» "
            "и откроется для ручных ответов."
        )
        self.start_attempt_btn.clicked.connect(self.on_start_attempt)
        left_buttons.addWidget(self.start_attempt_btn)
        self.open_attempt_btn = QPushButton("Открыть…")
        self.open_attempt_btn.setToolTip(
            "Открыть сохранённую попытку из папки attempts/."
        )
        self.open_attempt_btn.clicked.connect(self.on_open_attempt_file)
        left_buttons.addWidget(self.open_attempt_btn)
        self.refresh_progress_btn = QPushButton("Обновить баллы")
        self.refresh_progress_btn.clicked.connect(self.on_load_progress)
        left_buttons.addWidget(self.refresh_progress_btn)
        self.add_process_btn = QPushButton("Запустить в фоне")
        self.add_process_btn.setToolTip(
            "Запустить выбранные ЦДЗ в фоне: задачи сразу появятся "
            "в колонке «Трей»."
        )
        self.add_process_btn.clicked.connect(self.on_add_processes)
        left_buttons.addWidget(self.add_process_btn)
        left_layout.addLayout(left_buttons)
        top_splitter.addWidget(left_card)

        # --- Правая панель: запуск и задания ---
        right_widget = QWidget()
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(9)

        self.attempt_label = QLabel("Попытка не выбрана")
        self.attempt_label.setWordWrap(True)
        self.attempt_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        right_layout.addWidget(self.attempt_label)

        self.auto_group = QGroupBox(
            "Автоматическое прохождение (в фоне)"
        )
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
        self.run_auto_btn = QPushButton("Запустить auto в фоне")
        self.run_auto_btn.setObjectName("PrimaryButton")
        self.run_auto_btn.setDefault(True)
        self.run_auto_btn.setToolTip(
            "Запустить auto-прохождение открытой попытки в фоне. "
            "Задача появится в колонке «Трей», ход — в отдельном окне."
        )
        self.run_auto_btn.clicked.connect(self.on_run_auto)
        auto_buttons.addWidget(self.run_auto_btn)
        self.complete_btn = QPushButton("Завершить тест")
        self.complete_btn.setObjectName("FinishButton")
        self.complete_btn.setMinimumHeight(36)
        self.complete_btn.setToolTip(
            "Завершить открытую попытку и отправить её на проверку."
        )
        self.complete_btn.clicked.connect(self.on_complete_attempt)
        auto_buttons.addWidget(self.complete_btn)
        auto_buttons.addStretch(1)
        auto_layout.addLayout(auto_buttons)
        right_layout.addWidget(self.auto_group)

        self.simple_panel = self._build_simple_panel()
        right_layout.addWidget(self.simple_panel, 1)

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
        self.task_table.setAlternatingRowColors(True)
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
        self.task_detail.setMaximumHeight(150)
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
        self.send_answer_btn.setObjectName("PrimaryButton")
        self.send_answer_btn.clicked.connect(self.on_send_answer)
        answer_row.addWidget(self.send_answer_btn)
        manual_layout.addLayout(answer_row)

        self.hint_card = QFrame()
        self.hint_card.setObjectName("Card")
        hint_layout = QVBoxLayout(self.hint_card)
        hint_layout.setContentsMargins(18, 16, 18, 16)
        hint_layout.setSpacing(8)
        self.hint_title = QLabel("Как начать")
        self.hint_title.setObjectName("CardTitle")
        hint_layout.addWidget(self.hint_title)
        self.hint_text = QLabel("")
        self.hint_text.setObjectName("Hint")
        self.hint_text.setWordWrap(True)
        self.hint_text.setTextFormat(Qt.TextFormat.RichText)
        hint_layout.addWidget(self.hint_text)
        hint_layout.addStretch(1)
        right_layout.addWidget(self.hint_card, 1)

        top_splitter.addWidget(right_widget)
        top_splitter.setStretchFactor(0, 3)
        top_splitter.setStretchFactor(1, 2)
        top_splitter.setSizes([830, 600])

        # --- Нижние вкладки ---
        self.output_tabs = QTabWidget()
        self.output_tabs.addTab(self.manual_group, "Задания")
        self._build_log_tabs()
        vertical_splitter.addWidget(self.output_tabs)
        vertical_splitter.setStretchFactor(0, 3)
        vertical_splitter.setStretchFactor(1, 2)
        vertical_splitter.setSizes([560, 420])

        # Индикатор выполнения в строке состояния.
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setFixedWidth(150)
        self.progress.setVisible(False)
        self.statusBar().addPermanentWidget(self.progress)
        self.process_status_label = QLabel("Фоновые задачи: нет")
        self.statusBar().addPermanentWidget(self.process_status_label)
        self.background_btn = QPushButton("Открыть задачу")
        self.background_btn.setToolTip(
            "Открыть окно задачи (все задачи также в колонке «Трей»)."
        )
        self.background_btn.clicked.connect(self.on_open_background_tasks)
        self.background_btn.setVisible(False)
        self.statusBar().addPermanentWidget(self.background_btn)

        self.tray_panel = self._build_tray_panel()
        workspace_splitter.addWidget(self.tray_panel)
        workspace_splitter.setCollapsible(0, False)
        workspace_splitter.setCollapsible(1, False)
        workspace_splitter.setStretchFactor(0, 1)
        workspace_splitter.setStretchFactor(1, 0)
        workspace_splitter.setSizes([1200, 300])

    def _build_tray_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("Card")
        panel.setMinimumWidth(260)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        title_row = QHBoxLayout()
        title = QLabel("Трей")
        title.setObjectName("CardTitle")
        title_row.addWidget(title)
        title_row.addStretch(1)
        self.tray_count_label = QLabel("пусто")
        self.tray_count_label.setObjectName("Hint")
        title_row.addWidget(self.tray_count_label)
        layout.addLayout(title_row)

        hint = QLabel(
            "Каждая запущенная попытка сразу появляется здесь: можно "
            "следить за очередью, открывать окна и управлять задачами."
        )
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.tray_table = QTableWidget(0, 3)
        self.tray_table.setHorizontalHeaderLabels(["ЦДЗ", "Статус", "Время"])
        self.tray_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.tray_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.tray_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.tray_table.setAlternatingRowColors(True)
        self.tray_table.verticalHeader().setVisible(False)
        self.tray_table.verticalHeader().setDefaultSectionSize(26)
        tray_header = self.tray_table.horizontalHeader()
        tray_header.setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        tray_header.setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents
        )
        tray_header.setSectionResizeMode(
            2, QHeaderView.ResizeMode.ResizeToContents
        )
        self.tray_table.itemSelectionChanged.connect(
            self._on_tray_selection_changed
        )
        self.tray_table.itemDoubleClicked.connect(
            lambda *_: self.on_open_selected_tray_job()
        )
        layout.addWidget(self.tray_table, 1)

        self.tray_empty_label = QLabel(
            "Пока пусто.\nКаждая запущенная попытка сразу появится здесь "
            "и в системном трее."
        )
        self.tray_empty_label.setObjectName("Hint")
        self.tray_empty_label.setWordWrap(True)
        self.tray_empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.tray_empty_label, 1)

        buttons_row = QHBoxLayout()
        self.tray_open_btn = QPushButton("Открыть")
        self.tray_open_btn.setToolTip("Открыть окно выбранной задачи")
        self.tray_open_btn.clicked.connect(self.on_open_selected_tray_job)
        buttons_row.addWidget(self.tray_open_btn)
        self.tray_cancel_btn = QPushButton("Убрать")
        self.tray_cancel_btn.setToolTip(
            "Убрать выбранную задачу из очереди"
        )
        self.tray_cancel_btn.clicked.connect(self.on_cancel_selected_tray_job)
        buttons_row.addWidget(self.tray_cancel_btn)
        layout.addLayout(buttons_row)

        buttons_row_2 = QHBoxLayout()
        self.tray_retry_btn = QPushButton("Повторить")
        self.tray_retry_btn.setToolTip("Повторить выбранную задачу")
        self.tray_retry_btn.clicked.connect(self.on_retry_selected_tray_job)
        buttons_row_2.addWidget(self.tray_retry_btn)
        self.tray_clear_btn = QPushButton("Очистить")
        self.tray_clear_btn.setToolTip("Очистить завершённые задачи")
        self.tray_clear_btn.clicked.connect(self.on_clear_processes)
        buttons_row_2.addWidget(self.tray_clear_btn)
        layout.addLayout(buttons_row_2)
        return panel

    def _build_simple_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("Card")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(9)

        title = QLabel("Что делать?")
        title.setObjectName("CardTitle")
        layout.addWidget(title)

        self.simple_step_label = QLabel("")
        self.simple_step_label.setWordWrap(True)
        self.simple_step_label.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self.simple_step_label)

        self.simple_selection_label = QLabel("")
        self.simple_selection_label.setObjectName("Hint")
        self.simple_selection_label.setWordWrap(True)
        self.simple_selection_label.setTextFormat(Qt.TextFormat.RichText)
        self.simple_selection_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        layout.addWidget(self.simple_selection_label)

        time_row = QHBoxLayout()
        time_row.addWidget(QLabel("Время на ЦДЗ:"))
        self.simple_duration_spin = QDoubleSpinBox()
        self.simple_duration_spin.setRange(0.0, 240.0)
        self.simple_duration_spin.setDecimals(1)
        self.simple_duration_spin.setSuffix(" мин")
        self.simple_duration_spin.setMinimumWidth(120)
        self.simple_duration_spin.setToolTip(
            "На сколько минут растянуть автоматическое прохождение ЦДЗ. "
            "0 — без задержки."
        )
        self.simple_duration_spin.setValue(self.duration_spin.value())
        self.simple_duration_spin.valueChanged.connect(
            self.duration_spin.setValue
        )
        self.duration_spin.valueChanged.connect(
            self.simple_duration_spin.setValue
        )
        time_row.addWidget(self.simple_duration_spin)
        time_hint = QLabel("0 — без задержки")
        time_hint.setObjectName("Hint")
        time_row.addWidget(time_hint)
        time_row.addStretch(1)
        layout.addLayout(time_row)

        selected_buttons = QHBoxLayout()
        self.simple_solve_btn = QPushButton("Решить автоматически")
        self.simple_solve_btn.setObjectName("PrimaryButton")
        self.simple_solve_btn.setMinimumHeight(38)
        self.simple_solve_btn.setToolTip(
            "Запустить выбранные ЦДЗ в фоне: будут созданы новые попытки "
            "и подобраны ответы. Следить за задачами можно в колонке «Трей»."
        )
        self.simple_solve_btn.clicked.connect(self.on_add_processes)
        selected_buttons.addWidget(self.simple_solve_btn)
        self.simple_manual_btn = QPushButton("Начать вручную")
        self.simple_manual_btn.setMinimumHeight(38)
        self.simple_manual_btn.setToolTip(
            "Создать новую попытку: она сразу появится в колонке «Трей» "
            "и откроется для ручных ответов."
        )
        self.simple_manual_btn.clicked.connect(self.on_start_attempt)
        selected_buttons.addWidget(self.simple_manual_btn)
        layout.addLayout(selected_buttons)

        self.simple_open_saved_btn = QPushButton(
            "Открыть сохранённую попытку…"
        )
        self.simple_open_saved_btn.clicked.connect(self.on_open_attempt_file)
        layout.addWidget(self.simple_open_saved_btn)

        separator = QFrame()
        separator.setObjectName("Separator")
        separator.setFrameShape(QFrame.Shape.HLine)
        layout.addWidget(separator)

        attempt_title = QLabel("Текущий тест")
        attempt_title.setObjectName("CardTitle")
        layout.addWidget(attempt_title)

        self.simple_attempt_label = QLabel("")
        self.simple_attempt_label.setObjectName("Hint")
        self.simple_attempt_label.setWordWrap(True)
        self.simple_attempt_label.setTextFormat(Qt.TextFormat.RichText)
        self.simple_attempt_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        layout.addWidget(self.simple_attempt_label)

        attempt_buttons = QHBoxLayout()
        self.simple_auto_btn = QPushButton("Дорешать автоматически")
        self.simple_auto_btn.setToolTip(
            "Продолжить auto-прохождение открытой попытки в фоне."
        )
        self.simple_auto_btn.clicked.connect(self.on_run_auto)
        attempt_buttons.addWidget(self.simple_auto_btn)
        self.simple_tasks_btn = QPushButton("Задания и ручной ответ")
        self.simple_tasks_btn.clicked.connect(self.on_show_tasks)
        attempt_buttons.addWidget(self.simple_tasks_btn)
        layout.addLayout(attempt_buttons)

        self.simple_finish_hint = QLabel(
            "Когда ответы готовы, заверши тест:"
        )
        self.simple_finish_hint.setObjectName("Hint")
        layout.addWidget(self.simple_finish_hint)

        self.simple_complete_btn = QPushButton("Завершить тест")
        self.simple_complete_btn.setObjectName("FinishButton")
        self.simple_complete_btn.setMinimumHeight(44)
        self.simple_complete_btn.setToolTip(
            "Завершить открытую попытку и отправить её на проверку. "
            "Кнопка станет активной, когда попытка открыта."
        )
        self.simple_complete_btn.clicked.connect(self.on_complete_attempt)
        layout.addWidget(self.simple_complete_btn)

        layout.addStretch(1)

        self.simple_background_info = QLabel("")
        self.simple_background_info.setObjectName("Hint")
        self.simple_background_info.setWordWrap(True)
        layout.addWidget(self.simple_background_info)
        self.simple_background_btn = QPushButton("Открыть фоновую задачу")
        self.simple_background_btn.clicked.connect(
            self.on_open_background_tasks
        )
        self.simple_background_btn.setVisible(False)
        layout.addWidget(self.simple_background_btn)
        return panel

    def _build_log_tabs(self) -> None:
        self.log_edit = QPlainTextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setFont(QFont("monospace", 9))
        self.output_tabs.addTab(self.log_edit, "Журнал")

        self.summary_edit = QTextEdit()
        self.summary_edit.setReadOnly(True)
        self.summary_edit.setFont(QFont("monospace", 9))
        self.output_tabs.addTab(self.summary_edit, "Итоговая сводка")

        self.prompt_widget = QWidget()
        prompt_layout = QVBoxLayout(self.prompt_widget)
        prompt_layout.setContentsMargins(10, 10, 10, 10)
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
        self.output_tabs.addTab(
            self.prompt_widget, "Промт для нейросети"
        )

    # ------------------------------------------------------------------
    # Состояние и управление
    # ------------------------------------------------------------------

    def _refresh_token_status(self) -> None:
        colors = getattr(self, "colors", LIGHT_COLORS)
        token = cdz.get_env("MESH_TOKEN") or ""
        refresh_token = bool(cdz.get_env("MESH_REFRESH_TOKEN"))
        if not token:
            text = "Токен не задан"
            color = colors["danger"]
            background = colors["danger_soft"]
            border = colors["danger"]
        else:
            seconds = cdz.token_seconds_left(token)
            if seconds is None:
                text = "Токен задан"
                color = colors["warning"]
                background = colors["accent_soft"]
                border = colors["border_strong"]
            elif seconds > 0:
                text = "Токен до " + cdz.token_expiry_text(token)
                if seconds > 300:
                    color = colors["success"]
                    background = colors["accent_soft"]
                    border = colors["border_strong"]
                else:
                    color = colors["warning"]
                    background = colors["accent_soft"]
                    border = colors["warning"]
            else:
                text = "Токен истёк"
                color = colors["danger"]
                background = colors["danger_soft"]
                border = colors["danger"]
        refresh_text = "авто" if refresh_token else "без авто"
        self.token_label.setText(f"{text} · {refresh_text}")
        self.token_label.setToolTip(
            "MESH_TOKEN: "
            + (cdz.token_expiry_text(token) if token else "не задан")
            + "\nАвтообновление: "
            + ("да" if refresh_token else "нет")
        )
        self.token_label.setStyleSheet(
            f"color: {color}; background: {background}; "
            f"border: 1px solid {border}; border-radius: 9px; "
            "padding: 6px 12px; font-weight: 600;"
        )

    def _set_busy(self, busy: bool, message: str = "") -> None:
        self.busy = busy
        self.progress.setVisible(busy)
        if busy and message:
            self.statusBar().showMessage(message)
        elif not busy:
            self.statusBar().clearMessage()
        self._update_controls()

    def on_simple_mode_toggled(self, checked: bool) -> None:
        self.simple_mode = bool(checked)
        settings = ui_settings()
        settings.setValue("appearance/simple_mode", self.simple_mode)
        settings.sync()
        self._apply_mode_visibility()
        self._update_controls()
        self.statusBar().showMessage(
            "Простой режим включён"
            if self.simple_mode
            else "Обычный режим включён"
        )

    def _apply_mode_visibility(self) -> None:
        simple = bool(self.simple_mode)
        self.simple_mode_btn.blockSignals(True)
        self.simple_mode_btn.setChecked(simple)
        self.simple_mode_btn.blockSignals(False)
        self.simple_mode_btn.setToolTip(
            "Включён простой режим: только главные действия и подсказки.\n"
            "Нажми, чтобы показать расширенные настройки."
            if simple
            else "Обычный режим со всеми параметрами.\n"
            "Нажми, чтобы включить простой режим."
        )
        self.simple_panel.setVisible(simple)
        self.auto_group.setVisible(not simple)
        self.hint_card.setVisible(not simple)
        self.attempt_label.setVisible(not simple)
        self.start_attempt_btn.setVisible(not simple)
        self.open_attempt_btn.setVisible(not simple)
        self.add_process_btn.setVisible(not simple)

        has_attempt = self.attempt is not None
        self.output_tabs.setVisible((not simple) or has_attempt)
        manual_index = self.output_tabs.indexOf(self.manual_group)
        log_index = self.output_tabs.indexOf(self.log_edit)
        summary_index = self.output_tabs.indexOf(self.summary_edit)
        prompt_index = self.output_tabs.indexOf(self.prompt_widget)
        if manual_index >= 0:
            self.output_tabs.setTabVisible(manual_index, True)
        if log_index >= 0:
            self.output_tabs.setTabVisible(log_index, not simple)
        if summary_index >= 0:
            self.output_tabs.setTabVisible(summary_index, True)
        if prompt_index >= 0:
            self.output_tabs.setTabVisible(prompt_index, not simple)
        if simple and has_attempt:
            current = self.output_tabs.currentWidget()
            if current not in (self.manual_group, self.summary_edit):
                self.output_tabs.setCurrentWidget(self.manual_group)

    def _update_controls(self) -> None:
        busy = self.busy
        has_attempt = self.attempt is not None
        has_selection = bool(self._selected_items())
        has_task = has_attempt and self.task_table.currentRow() >= 0
        active_processes = self._active_process_count()
        has_processes = bool(self.process_jobs)

        self.settings_btn.setEnabled(True)
        self.token_link_btn.setEnabled(True)
        self.show_list_btn.setEnabled(not busy)
        self.check_token_btn.setEnabled(not busy)
        self.open_attempt_btn.setEnabled(not busy)
        self.refresh_progress_btn.setEnabled(
            not busy and bool(self.items) and active_processes == 0
        )
        self.start_attempt_btn.setEnabled(not busy and has_selection)
        self.add_process_btn.setEnabled(not busy and has_selection)
        self.auto_group.setEnabled(not busy)
        self.manual_group.setEnabled(not busy and has_attempt)
        self.run_auto_btn.setEnabled(
            not busy and has_attempt and bool(self.challenge_id)
        )
        self.complete_btn.setEnabled(
            not busy and has_attempt and bool(self.challenge_id)
        )
        self.send_answer_btn.setEnabled(not busy and has_task)
        self.copy_prompt_btn.setEnabled(bool(self.current_prompt))
        self.save_prompt_btn.setEnabled(bool(self.current_prompt))
        self.simple_solve_btn.setEnabled(not busy and has_selection)
        self.simple_manual_btn.setEnabled(not busy and has_selection)
        self.simple_open_saved_btn.setEnabled(not busy)
        self.simple_auto_btn.setEnabled(
            not busy and has_attempt and bool(self.challenge_id)
        )
        self.simple_tasks_btn.setEnabled(not busy and has_attempt)
        self.simple_complete_btn.setEnabled(
            not busy and has_attempt and bool(self.challenge_id)
        )
        self.background_btn.setVisible(has_processes)
        self.background_btn.setEnabled(has_processes)
        if has_processes:
            self.background_btn.setText(
                f"Открыть задачу ({len(self.process_jobs)})"
            )
        self._update_hint_card(has_attempt)
        self._update_simple_panel()

    def _update_hint_card(self, has_attempt: bool) -> None:
        if has_attempt:
            self.hint_title.setText("Текущая попытка")
            answered = len(self.meta.get("answers") or {})
            self.hint_text.setText(
                f"Заданий: {len(self.tasks)} · отвечено: {answered}.<br><br>"
                "Список заданий и ручной ответ — во вкладке "
                "<b>«Задания»</b> внизу.<br>"
                "«Запустить auto в фоне» откроет отдельное окно задачи. "
                "Когда ответы готовы, нажми <b>«Завершить тест»</b>."
            )
        else:
            self.hint_title.setText("Как начать")
            self.hint_text.setText(
                "<b>1.</b> Выбери ЦДЗ в списке слева.<br>"
                "<b>2.</b> Нажми «Начать вручную», чтобы создать попытку "
                "(она сразу появится в колонке «Трей»), или «Запустить "
                "в фоне», чтобы решать ЦДЗ автоматически.<br>"
                "<b>3.</b> Когда ответы готовы, нажми "
                "<b>«Завершить тест»</b>.<br>"
                "<b>4.</b> «Простой режим» оставляет только главные кнопки; "
                "«Настройки» — тема, шрифт, токен и число задач.<br><br>"
                "<b>Dry-run</b> — примерочный режим: ответы не отправляются, "
                "реальная попытка не создаётся."
            )

    def _update_simple_panel(self) -> None:
        if not hasattr(self, "simple_step_label"):
            return
        selected = self.selected_item
        has_token = bool(cdz.get_env("MESH_TOKEN"))
        if self.attempt is not None:
            step = (
                "<b>Шаг 3 · Заверши тест.</b> Проверь ответы во вкладке "
                "«Задания» внизу. Когда всё готово, нажми большую кнопку "
                "<b>«Завершить тест»</b>."
            )
        elif not has_token:
            step = (
                "<b>Шаг 1 · Введи токен.</b> Нажми «Настройки» вверху и "
                "вставь MESH_TOKEN. Потом нажми «Показать ЦДЗ»."
            )
        elif not self.items:
            step = (
                "<b>Шаг 1 · Найди задания.</b> Выбери период и нажми "
                "«Показать ЦДЗ» в списке слева."
            )
        elif selected is None:
            step = (
                "<b>Шаг 1 · Выбери ЦДЗ.</b> Нажми на строку в списке слева."
            )
        else:
            step = (
                "<b>Шаг 2 · Запусти решение.</b> Нажми "
                "<b>«Решить автоматически»</b> — задача пойдёт в фон "
                "(следить за ней можно в колонке «Трей»). Или нажми "
                "<b>«Начать вручную»</b>, чтобы отвечать самому."
            )
        self.simple_step_label.setText(step)

        if selected is not None:
            progress = self._selected_progress_text(
                self._progress_for(selected)
            )
            self.simple_selection_label.setText(
                f"Выбрано: <b>{selected.subject} — {selected.title}</b>"
                f" ({selected.event_date})<br>{progress}"
            )
        elif self.attempt is not None:
            subject, title = self._subject_and_title()
            self.simple_selection_label.setText(
                f"Открыт тест: <b>{subject} — {title}</b>"
            )
        else:
            self.simple_selection_label.setText("ЦДЗ не выбрано.")

        if self.attempt is not None:
            subject, title = self._subject_and_title()
            answered = len(self.meta.get("answers") or {})
            extra = ""
            if self.save_path is not None:
                extra = f"<br>Файл: {self.save_path.name}"
            self.simple_attempt_label.setText(
                f"<b>{subject} — {title}</b><br>"
                f"Заданий: {len(self.tasks)} · отвечено: {answered}{extra}"
            )
        else:
            self.simple_attempt_label.setText(
                "Попытка ещё не открыта. Выбери ЦДЗ и нажми «Начать "
                "вручную» или «Решить автоматически»."
            )

        active = self._active_process_count()
        queued = self._queued_process_count()
        total = len(self.process_jobs)
        if total:
            if active or queued:
                info = (
                    f"Фоновые задачи: {active} выполняется, "
                    f"{queued} в очереди."
                )
            else:
                info = f"Фоновые задачи: готово или завершено — {total}."
            self.simple_background_info.setText(
                info + " Задачи доступны в колонке «Трей»."
            )
            self.simple_background_btn.setVisible(True)
            self.simple_background_btn.setText(
                "Открыть фоновую задачу" + (f" ({total})" if total > 1 else "")
            )
        else:
            self.simple_background_info.setText(
                "Задачи появятся здесь и в колонке «Трей» сразу после "
                "запуска — как только начнётся попытка."
            )
            self.simple_background_btn.setVisible(False)

    def on_show_tasks(self) -> None:
        if self.attempt is None:
            return
        self.output_tabs.setVisible(True)
        self.output_tabs.setCurrentWidget(self.manual_group)
        self.statusBar().showMessage("Открыты задания и ручной ответ")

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
            self._schedule_progress_refresh()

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

    def on_open_settings(self) -> None:
        token_before = cdz.get_env("MESH_TOKEN")
        dialog = SettingsDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._load_ui_settings()
        self._apply_appearance()
        self._apply_mode_visibility()
        self.session = None
        self.auth = None
        self.cfg = None
        token_after = cdz.get_env("MESH_TOKEN")
        if token_before != token_after:
            self.progress_by_key.clear()
            if self.items:
                self._update_progress_cells()
        self._refresh_token_status()
        self._update_controls()
        if token_after:
            self.on_check_token()
        else:
            self.statusBar().showMessage(
                "Токен не задан — открой настройки и вставь MESH_TOKEN"
            )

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
            self.pending_progress = self.auto_progress and bool(items)
            if items:
                if self.auto_progress:
                    self._append_log(
                        f"Найдено ЦДЗ: {len(items)}. "
                        "Загружаю количество попыток и баллы…\n"
                    )
                else:
                    self._append_log(
                        f"Найдено ЦДЗ: {len(items)}. "
                        "Баллы можно загрузить кнопкой «Обновить баллы».\n"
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

    def _status_color(self, summary: dict[str, Any] | None) -> str:
        colors = self.colors
        if summary is None:
            return colors["muted"]
        if summary.get("status") == "error":
            return colors["danger"]
        if summary.get("status") == "completed":
            return colors["success"]
        if summary.get("status") == "open":
            return colors["warning"]
        return colors["muted"]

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
        self.list_count_label.setText(
            f"Найдено: {len(self.items)}" if self.items else ""
        )
        self._update_controls()

    def _update_progress_cells(self) -> None:
        for row, item in enumerate(self.items):
            if row < self.cdz_table.rowCount():
                self._set_progress_row(row, item)
        self._update_selected_progress()

    def _selected_items(self) -> list[cdz.CdzItem]:
        selection = self.cdz_table.selectionModel()
        rows: set[int] = set()
        if selection is not None:
            rows = {index.row() for index in selection.selectedRows()}
        if not rows and self.cdz_table.currentRow() >= 0:
            rows = {self.cdz_table.currentRow()}
        result: list[cdz.CdzItem] = []
        for row in sorted(rows):
            cell = self.cdz_table.item(row, 0)
            item = cell.data(Qt.ItemDataRole.UserRole) if cell else None
            if isinstance(item, cdz.CdzItem):
                result.append(item)
        return result

    # ------------------------------------------------------------------
    # Фоновые задачи и системный трей
    # ------------------------------------------------------------------

    def _job_by_id(self, job_id: int) -> ProcessJob | None:
        for job in self.process_jobs:
            if job.job_id == job_id:
                return job
        return None

    def _active_process_count(self) -> int:
        return sum(
            1 for job in self.process_jobs if job.status == "running"
        )

    def _queued_process_count(self) -> int:
        return sum(1 for job in self.process_jobs if job.status == "queued")

    def _preferred_process_job(self) -> ProcessJob | None:
        for job in reversed(self.process_jobs):
            if job.status == "running":
                return job
        for job in reversed(self.process_jobs):
            if job.status == "queued":
                return job
        return self.process_jobs[-1] if self.process_jobs else None

    @staticmethod
    def _process_mode_text(job: ProcessJob) -> str:
        return process_job_mode_text(job)

    def _process_status_text(self, job: ProcessJob) -> tuple[str, str]:
        return process_status_text(job, self.colors)

    @staticmethod
    def _format_elapsed(seconds: float) -> str:
        return format_elapsed(seconds)

    # --- Боковая колонка «Трей» -------------------------------------

    def _job_elapsed_text(self, job: ProcessJob) -> str:
        if job.started_at is None:
            return "—"
        end = (
            job.finished_at
            if job.finished_at is not None
            else time.monotonic()
        )
        return format_elapsed(end - job.started_at)

    def _selected_tray_job(self) -> ProcessJob | None:
        if not hasattr(self, "tray_table"):
            return None
        row = self.tray_table.currentRow()
        if row < 0:
            selected = self.tray_table.selectionModel().selectedRows()
            if selected:
                row = selected[0].row()
        if row < 0:
            return None
        cell = self.tray_table.item(row, 0)
        if cell is None:
            return None
        job_id = cell.data(Qt.ItemDataRole.UserRole)
        try:
            return self._job_by_id(int(job_id))
        except (TypeError, ValueError):
            return None

    def _on_tray_selection_changed(self) -> None:
        self._update_tray_buttons()

    def _update_tray_buttons(self) -> None:
        if not hasattr(self, "tray_open_btn"):
            return
        finished = {"done", "error", "cancelled"}
        job = self._selected_tray_job()
        self.tray_open_btn.setEnabled(job is not None)
        self.tray_cancel_btn.setEnabled(
            job is not None and job.status == "queued"
        )
        self.tray_retry_btn.setEnabled(
            job is not None and job.status in finished
        )
        self.tray_clear_btn.setEnabled(
            any(candidate.status in finished for candidate in self.process_jobs)
        )

    def _refresh_tray_table(self) -> None:
        if not hasattr(self, "tray_table"):
            return
        selected = self._selected_tray_job()
        selected_id = selected.job_id if selected is not None else None
        jobs = list(self.process_jobs)
        self.tray_table.blockSignals(True)
        self.tray_table.clearSelection()
        self.tray_table.setRowCount(len(jobs))
        for row, job in enumerate(jobs):
            title_item = QTableWidgetItem(job.title)
            title_item.setData(Qt.ItemDataRole.UserRole, job.job_id)
            title_item.setToolTip(
                f"{job.title}\nРежим: {self._process_mode_text(job)}\n"
                f"Этап: {job.stage or '—'}"
            )
            status_text, status_color = self._process_status_text(job)
            status_item = QTableWidgetItem(status_text)
            status_item.setForeground(QColor(status_color))
            status_item.setToolTip(
                job.error or job.stage or status_text
            )
            time_item = QTableWidgetItem(self._job_elapsed_text(job))
            time_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            time_item.setToolTip("Время выполнения задачи")
            self.tray_table.setItem(row, 0, title_item)
            self.tray_table.setItem(row, 1, status_item)
            self.tray_table.setItem(row, 2, time_item)
            if selected_id == job.job_id:
                self.tray_table.selectRow(row)
        self.tray_table.blockSignals(False)
        self.tray_table.setVisible(bool(jobs))
        self.tray_empty_label.setVisible(not jobs)
        self.tray_count_label.setText(
            f"задач: {len(jobs)}" if jobs else "пусто"
        )
        self._update_tray_buttons()

    def _update_tray_times(self) -> None:
        if not hasattr(self, "tray_table"):
            return
        for row in range(self.tray_table.rowCount()):
            id_cell = self.tray_table.item(row, 0)
            time_cell = self.tray_table.item(row, 2)
            if id_cell is None or time_cell is None:
                continue
            job_id = id_cell.data(Qt.ItemDataRole.UserRole)
            try:
                job = self._job_by_id(int(job_id))
            except (TypeError, ValueError):
                continue
            if job is not None:
                time_cell.setText(self._job_elapsed_text(job))

    def on_open_selected_tray_job(self) -> None:
        job = self._selected_tray_job()
        if job is not None:
            self.open_process_window(job.job_id)

    def on_cancel_selected_tray_job(self) -> None:
        job = self._selected_tray_job()
        if job is not None:
            self.on_cancel_queued_job(job.job_id)

    def on_retry_selected_tray_job(self) -> None:
        job = self._selected_tray_job()
        if job is not None:
            self.on_retry_process_job(job.job_id)

    # --- Системный трей ---------------------------------------------

    def _init_tray(self) -> None:
        if (
            os.environ.get("CDZ_MESH_NO_TRAY") == "1"
            or not QSystemTrayIcon.isSystemTrayAvailable()
        ):
            self.tray = None
            self.tray_menu = None
            return
        tray = QSystemTrayIcon(self.app_icon, self)
        tray.setToolTip("ЦДЗ МЭШ")
        menu = QMenu(self)
        menu.aboutToShow.connect(self._populate_tray_menu)
        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        self.tray = tray
        self.tray_menu = menu

    @property
    def tray_available(self) -> bool:
        return self.tray is not None

    def _fill_process_menu(self, menu: QMenu) -> None:
        if not self.process_jobs:
            empty = menu.addAction("Нет фоновых задач")
            empty.setEnabled(False)
        else:
            header = menu.addAction("Фоновые задачи")
            header.setEnabled(False)
            for job in self.process_jobs:
                status_text, _color = self._process_status_text(job)
                action = menu.addAction(f"{job.title} — {status_text}")
                action.setToolTip(job.stage or status_text)
                action.triggered.connect(
                    lambda _checked=False, job_id=job.job_id: (
                        self.open_process_window(job_id)
                    )
                )
            menu.addSeparator()
            if any(
                job.status in {"done", "error", "cancelled"}
                for job in self.process_jobs
            ):
                clear_action = menu.addAction("Очистить завершённые")
                clear_action.triggered.connect(self.on_clear_processes)
            menu.addSeparator()
        show_action = menu.addAction("Открыть главное окно")
        show_action.triggered.connect(self._restore_main_window)
        settings_action = menu.addAction("Настройки…")
        settings_action.triggered.connect(self.on_open_settings)
        quit_action = menu.addAction("Выйти")
        quit_action.triggered.connect(self.quit_application)

    def _build_process_menu(self) -> QMenu:
        menu = QMenu(self)
        self._fill_process_menu(menu)
        return menu

    def _populate_tray_menu(self) -> None:
        if self.tray_menu is None:
            return
        self.tray_menu.clear()
        self._fill_process_menu(self.tray_menu)

    def _update_tray_visibility(self) -> None:
        if self.tray is None:
            return
        visible = bool(self.process_jobs) or self._hidden_to_tray
        if not visible:
            self.tray.hide()
            return
        self.tray.setToolTip(
            f"ЦДЗ МЭШ — фоновых задач: {len(self.process_jobs)} "
            f"({self._active_process_count()} выполняется)"
        )
        if not self.tray.isVisible():
            self.tray.show()

    def _show_process_menu(self) -> None:
        menu = self._build_process_menu()
        menu.exec(QCursor.pos())

    def _on_tray_activated(self, reason: Any) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            if self.process_jobs:
                self._show_process_menu()
            else:
                self._restore_main_window()
        elif reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self._restore_main_window()

    def _restore_main_window(self) -> None:
        self._hidden_to_tray = False
        self.showNormal()
        self.raise_()
        self.activateWindow()
        self._update_tray_visibility()

    # --- Окна фоновых задач -----------------------------------------

    def _ensure_process_window(self, job: ProcessJob) -> ProcessWindow:
        window = self.process_windows.get(job.job_id)
        if window is None:
            window = ProcessWindow(job, self)
            window.setWindowIcon(self.app_icon)
            window.open_attempt_requested.connect(
                self.on_open_process_attempt
            )
            window.retry_requested.connect(self.on_retry_process_job)
            window.cancel_requested.connect(self.on_cancel_queued_job)
            window.show_main_requested.connect(self._restore_main_window)
            self.process_windows[job.job_id] = window
            window.refresh(job, self.colors)
        return window

    def open_process_window(self, job_id: int) -> ProcessWindow | None:
        job = self._job_by_id(int(job_id))
        if job is None:
            return None
        window = self._ensure_process_window(job)
        window.refresh(job, self.colors)
        window.showNormal()
        window.raise_()
        window.activateWindow()
        return window

    def on_open_background_tasks(self) -> None:
        if not self.process_jobs:
            return
        if len(self.process_jobs) == 1:
            self.open_process_window(self.process_jobs[0].job_id)
            return
        self._show_process_menu()

    def _refresh_process_windows(self) -> None:
        for job_id, window in list(self.process_windows.items()):
            job = self._job_by_id(job_id)
            if job is None:
                window.hide()
                window.deleteLater()
                self.process_windows.pop(job_id, None)
                continue
            window.refresh(job, self.colors)

    def _refresh_process_ui(self) -> None:
        active = self._active_process_count()
        queued = self._queued_process_count()
        if not self.process_jobs:
            text = "Фоновые задачи: нет"
        elif active == 0 and queued == 0:
            text = f"Фоновые задачи: готово — {len(self.process_jobs)}"
        else:
            text = (
                f"Фоновые задачи: {active} активн. · {queued} в очереди"
            )
        self.process_status_label.setText(text)
        self._refresh_process_windows()
        self._refresh_tray_table()
        self._update_tray_visibility()
        self._update_controls()

    def _append_process_log(self, job: ProcessJob, text: str) -> None:
        if not text:
            return
        job.log += text
        window = self.process_windows.get(job.job_id)
        if window is not None:
            window.append_log(text)

    def _on_process_output(self, job_id: int, text: str) -> None:
        job = self._job_by_id(job_id)
        if job is not None:
            self._append_process_log(job, text)

    def _on_process_stage(self, job_id: int, text: str) -> None:
        job = self._job_by_id(job_id)
        if job is None:
            return
        job.stage = text
        self._append_process_log(job, f"\n▶ {text}\n")
        self._refresh_process_ui()

    def _on_process_succeeded(self, job_id: int, result: Any) -> None:
        job = self._job_by_id(job_id)
        if job is None:
            return
        data = result if isinstance(result, dict) else {}
        manual = bool(data.get("manual_start"))
        job.status = "done"
        job.stage = "Попытка создана" if manual else "Готово"
        job.finished_at = time.monotonic()
        job.result = data
        job.challenge_id = str(data.get("challenge_id") or "")
        job.attempt_id = data.get("attempt_id")
        save_path = data.get("save_path")
        if save_path:
            job.save_path = Path(str(save_path))
        answered = data.get("answered")
        tasks = data.get("tasks")
        if manual:
            message = "Ручная попытка создана."
        elif data.get("dry_run"):
            message = "Dry-run завершён: ответы не отправлены."
        elif answered is not None and tasks:
            message = f"Готово: ответов {answered}/{tasks}."
        else:
            message = "Готово."
        if job.save_path:
            message += f" Попытка: {job.save_path.name}"
        self._append_process_log(job, f"\n✓ {message}\n")
        self._append_log(
            f"Задача #{job.job_id} завершена: "
            f"{job.title} — {message}\n"
        )
        if manual:
            self._apply_manual_attempt_result(job, data)
        self._refresh_current_attempt_from_job(job)
        self._refresh_process_ui()

    def _apply_manual_attempt_result(
        self, job: ProcessJob, data: dict[str, Any]
    ) -> None:
        save_path = job.save_path
        cfg = data.get("cfg")
        session = data.get("session")
        auth = data.get("auth")
        player = data.get("player")
        challenge_id = str(
            data.get("challenge_id") or job.challenge_id or ""
        )
        attempt = data.get("attempt")
        meta = dict(data.get("meta") or {})
        if not meta and save_path is not None:
            try:
                meta, attempt = cdz.load_attempt_file(save_path)
            except cdz.CdzError:
                meta = {}
        self._set_attempt_state(
            cfg=cfg,
            session=session,
            auth=auth,
            item=job.item,
            player=player,
            challenge_id=challenge_id,
            save_path=save_path,
            meta=meta,
            attempt=attempt,
        )
        self._refresh_token_status()
        info = data.get("info") or {}
        if isinstance(info, dict) and info:
            self._append_log(
                f"Попытка создана: заданий "
                f"{info.get('task_total_count', len(self.tasks))}, "
                f"попыток уже {info.get('number_of_attempt', '?')}.\n"
            )
        if save_path is not None:
            self._append_log(f"Сохранено: {save_path}\n")
        self.statusBar().showMessage("Попытка создана")

    def _refresh_current_attempt_from_job(self, job: ProcessJob) -> None:
        if job.status != "done":
            return
        if not isinstance(job.options.get("existing_attempt"), dict):
            return
        if (
            self.save_path is None
            or job.save_path is None
            or Path(self.save_path) != Path(job.save_path)
            or not Path(job.save_path).exists()
        ):
            return
        try:
            meta, attempt = cdz.load_attempt_file(job.save_path)
        except cdz.CdzError:
            return
        self._set_attempt_state(meta=meta, attempt=attempt)
        self._save_prompt(silent=True)

    def _on_process_failed(
        self, job_id: int, message: str, tb: str
    ) -> None:
        job = self._job_by_id(job_id)
        if job is None:
            return
        job.status = "error"
        job.stage = "Ошибка"
        job.error = message
        job.finished_at = time.monotonic()
        cdz.logger.error(
            "GUI фоновая задача %s: %s\n%s", job_id, message, tb
        )
        self._append_process_log(job, f"\n✗ Ошибка: {message}\n")
        if tb:
            self._append_process_log(job, tb + "\n")
        self._append_log(
            f"Фоновая задача #{job.job_id} завершилась с ошибкой: "
            f"{message}\n"
        )
        self._refresh_process_ui()
        self.statusBar().showMessage(f"Фоновая задача #{job_id}: ошибка")
        if cdz.MESH_REFRESH_LINK in message or "MESH_TOKEN" in message:
            self._append_log(
                "⚠ Ошибка токена в фоновой задаче. Открой «Настройки» и "
                "обнови MESH_TOKEN.\n"
            )

    def _on_process_finished(self, job_id: int) -> None:
        thread = self.process_threads.pop(job_id, None)
        if thread is not None:
            thread.deleteLater()
        self._refresh_process_ui()
        self._start_queued_processes()
        if self._active_process_count() == 0:
            self._schedule_progress_refresh()

    def _run_process_job(
        self, job: ProcessJob, report: Callable[[str], None]
    ) -> dict[str, Any]:
        options = job.options
        item = job.item

        report("Загрузка конфигурации…")
        cfg = cdz.load_config()
        session = cdz.make_session(cfg.token)

        if options.get("manual_start"):
            report("Поиск ЦДЗ в дневнике…")
            player = cdz.resolve_player_url(session, cfg, item)
            challenge_id = str(player.get("challenge_id") or "")
            if not challenge_id:
                raise cdz.CdzError(
                    "Не удалось определить challenge_id ЦДЗ."
                )
            report("Авторизация в библиотеке МЭШ…")
            auth = cdz.authenticate_uchebnik(session, cfg)
            info = cdz.get_challenge_info(session, auth, challenge_id) or {}
            report("Создание реальной попытки…")
            attempt = cdz.start_attempt(
                session, auth, challenge_id, player
            )
            save_path = cdz.save_attempt(item, challenge_id, attempt)
            try:
                meta, current_attempt = cdz.load_attempt_file(save_path)
            except cdz.CdzError:
                meta, current_attempt = {}, attempt
            tasks = cdz.all_tasks(current_attempt) if current_attempt else []
            attempt_id = (
                current_attempt.get("challenge_attempt_id")
                or current_attempt.get("id")
                if current_attempt
                else None
            )
            return {
                "challenge_id": challenge_id,
                "attempt_id": attempt_id,
                "save_path": str(save_path),
                "answered": len(meta.get("answers") or {}),
                "tasks": len(tasks),
                "dry_run": False,
                "manual_start": True,
                "cfg": cfg,
                "session": session,
                "auth": auth,
                "player": player,
                "meta": meta,
                "attempt": current_attempt,
                "info": info,
            }

        existing = options.get("existing_attempt")
        if isinstance(existing, dict):
            challenge_id = str(existing.get("challenge_id") or "")
            if not challenge_id:
                raise cdz.CdzError(
                    "Не удалось определить challenge_id ЦДЗ."
                )
            attempt = existing.get("attempt")
            player = existing.get("player")
            raw_save_path = existing.get("save_path")
            save_path = (
                Path(str(raw_save_path)) if raw_save_path else None
            )
            already_answered = dict(
                existing.get("already_answered") or {}
            )

            report("Подключение к библиотеке МЭШ…")
            auth = cdz.authenticate_uchebnik(session, cfg)

            report("Подбор ответов и отправка…")
            cdz.run_auto(
                session,
                auth,
                challenge_id=challenge_id,
                attempt=attempt,
                item=item,
                player=player,
                save_path=save_path,
                already_answered=already_answered,
                answers_file=options.get("answers_file"),
                dry_run=bool(options.get("dry_run")),
                complete_mode=str(options.get("complete_mode") or "auto"),
                save_answers=(
                    not options.get("dry_run")
                    and not options.get("no_save_answers")
                ),
                platform=not options.get("no_platform"),
                duration_minutes=float(
                    options.get("duration_minutes") or 0
                ),
                duration_jitter_minutes=float(
                    options.get("duration_jitter_minutes") or 0
                ),
                title_hint=item.title,
                subject_hint=item.subject,
                task_numbers=options.get("task_numbers"),
                text_answers=bool(options.get("text_answers")),
            )
        else:
            report("Поиск ЦДЗ в дневнике…")
            player = cdz.resolve_player_url(session, cfg, item)
            challenge_id = str(player.get("challenge_id") or "")
            if not challenge_id:
                raise cdz.CdzError(
                    "Не удалось определить challenge_id ЦДЗ."
                )

            report("Авторизация в библиотеке МЭШ…")
            auth = cdz.authenticate_uchebnik(session, cfg)

            attempt: dict[str, Any] | None = None
            save_path: Path | None = None
            if not options.get("dry_run"):
                report("Создание реальной попытки…")
                attempt = cdz.start_attempt(
                    session, auth, challenge_id, player
                )
                save_path = cdz.save_attempt(item, challenge_id, attempt)

            report("Подбор ответов и отправка…")
            cdz.run_auto(
                session,
                auth,
                challenge_id=challenge_id,
                attempt=attempt,
                item=item,
                player=player,
                save_path=save_path,
                already_answered={},
                answers_file=options.get("answers_file"),
                dry_run=bool(options.get("dry_run")),
                complete_mode=str(options.get("complete_mode") or "auto"),
                save_answers=(
                    not options.get("dry_run")
                    and not options.get("no_save_answers")
                ),
                platform=not options.get("no_platform"),
                duration_minutes=float(
                    options.get("duration_minutes") or 0
                ),
                duration_jitter_minutes=float(
                    options.get("duration_jitter_minutes") or 0
                ),
                title_hint=item.title,
                subject_hint=item.subject,
                task_numbers=options.get("task_numbers"),
                text_answers=bool(options.get("text_answers")),
            )

        meta: dict[str, Any] = {}
        current_attempt = attempt
        if save_path is not None:
            meta, current_attempt = cdz.load_attempt_file(save_path)
        tasks = cdz.all_tasks(current_attempt) if current_attempt else []
        attempt_id = (
            current_attempt.get("challenge_attempt_id")
            or current_attempt.get("id")
            if current_attempt
            else None
        )
        return {
            "challenge_id": challenge_id,
            "attempt_id": attempt_id,
            "save_path": str(save_path) if save_path else None,
            "answered": len(meta.get("answers") or {}),
            "tasks": len(tasks),
            "dry_run": bool(options.get("dry_run")),
        }

    def _enqueue_process(
        self, item: cdz.CdzItem, options: dict[str, Any]
    ) -> ProcessJob:
        self.process_seq += 1
        job = ProcessJob(
            job_id=self.process_seq,
            item=item,
            options=dict(options),
        )
        self.process_jobs.append(job)
        self._append_process_log(
            job,
            f"ЦДЗ: {item.subject} — {item.title}\n"
            f"Режим: {self._process_mode_text(job)}\n",
        )
        self._refresh_process_ui()
        return job

    def _active_background_process_count(self) -> int:
        return sum(
            1
            for job in self.process_jobs
            if job.status == "running"
            and not job.options.get("manual_start")
        )

    def _start_process_job(self, job: ProcessJob) -> None:
        job.status = "running"
        job.started_at = time.monotonic()
        job.finished_at = None
        job.stage = "Запуск…"
        thread = ProcessThread(
            lambda report, current=job: self._run_process_job(
                current, report
            ),
            self,
        )
        thread.output.connect(
            lambda text, job_id=job.job_id: self._on_process_output(
                job_id, text
            )
        )
        thread.stage.connect(
            lambda text, job_id=job.job_id: self._on_process_stage(
                job_id, text
            )
        )
        thread.succeeded.connect(
            lambda result, job_id=job.job_id: self._on_process_succeeded(
                job_id, result
            )
        )
        thread.failed.connect(
            lambda message, tb, job_id=job.job_id: self._on_process_failed(
                job_id, message, tb
            )
        )
        thread.finished.connect(
            lambda job_id=job.job_id: self._on_process_finished(job_id)
        )
        self.process_threads[job.job_id] = thread
        thread.start()

    def _start_queued_processes(self) -> None:
        # Ручные попытки запускаются сразу и не занимают слоты фоновой
        # очереди; auto-задачи ждут, пока освободится место.
        for job in list(self.process_jobs):
            if (
                job.status == "queued"
                and job.options.get("manual_start")
            ):
                self._start_process_job(job)
        while self._active_background_process_count() < self.max_parallel:
            job = next(
                (
                    candidate
                    for candidate in self.process_jobs
                    if candidate.status == "queued"
                    and not candidate.options.get("manual_start")
                ),
                None,
            )
            if job is None:
                break
            self._start_process_job(job)
        self._refresh_process_ui()

    def _process_options_snapshot(self) -> dict[str, Any] | None:
        raw = self.tasks_edit.text().strip()
        task_numbers: set[int] | None = None
        if raw:
            try:
                task_numbers = cdz.parse_task_numbers(raw, None)
            except cdz.CdzError as exc:
                QMessageBox.warning(self, "Диапазон заданий", str(exc))
                return None
        answers_file = self.answers_file_edit.text().strip() or None
        if answers_file and not Path(answers_file).expanduser().exists():
            QMessageBox.warning(
                self, "Файл ответов", "Указанный файл не существует."
            )
            return None
        return {
            "dry_run": self.dry_run_cb.isChecked(),
            "complete_mode": str(self.complete_combo.currentData()),
            "task_numbers": task_numbers,
            "duration_minutes": float(self.duration_spin.value()),
            "duration_jitter_minutes": float(self.jitter_spin.value()),
            "answers_file": answers_file,
            "text_answers": self.text_answers_cb.isChecked(),
            "no_platform": self.no_platform_cb.isChecked(),
            "no_save_answers": self.no_save_cb.isChecked(),
            "reanswer": self.reanswer_cb.isChecked(),
        }

    def _confirm_process_start(
        self, items: list[cdz.CdzItem], options: dict[str, Any]
    ) -> bool:
        if options.get("dry_run"):
            return True
        existing = isinstance(options.get("existing_attempt"), dict)
        extra = ""
        if options.get("complete_mode") == "yes":
            extra = (
                "\n\nВнимание: включено принудительное завершение "
                "(yes) — попытки могут быть завершены частично."
            )
        if options.get("manual_start"):
            item = items[0]
            answer = QMessageBox.question(
                self,
                "Новая попытка",
                "Будет создана новая реальная попытка ЦДЗ.\n\n"
                f"Предмет: {item.subject}\n"
                f"ЦДЗ: {item.title}\n\n"
                "Задача сразу появится в колонке «Трей» и начнёт "
                "выполняться, даже если фоновая очередь занята."
                f"{extra}\n\nПродолжить?",
                QMessageBox.StandardButton.Yes
                | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            return answer == QMessageBox.StandardButton.Yes
        if existing:
            item = items[0]
            answer = QMessageBox.question(
                self,
                "Запустить auto в фоне",
                "Запустить auto-прохождение текущей попытки в фоне?\n\n"
                f"Предмет: {item.subject}\n"
                f"ЦДЗ: {item.title}\n\n"
                "За ходом можно следить в колонке «Трей» и в отдельном "
                f"окне задачи.{extra}\n\nПродолжить?",
                QMessageBox.StandardButton.Yes
                | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            return answer == QMessageBox.StandardButton.Yes
        preview = "\n".join(
            f"• {item.subject} — {item.title}" for item in items[:8]
        )
        if len(items) > 8:
            preview += f"\n… и ещё {len(items) - 8}"
        answer = QMessageBox.question(
            self,
            "Запустить в фоне",
            f"Будет запущено фоновых задач: {len(items)}.\n"
            "Для каждого ЦДЗ будет создана новая реальная попытка, "
            "а список задач появится в колонке «Трей»."
            f"\n\n{preview}{extra}\n\nПродолжить?",
            QMessageBox.StandardButton.Yes
            | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def on_add_processes(self) -> None:
        items = self._selected_items()
        if not items:
            QMessageBox.information(
                self,
                "Фоновые задачи",
                "Сначала выбери одно или несколько ЦДЗ в списке.",
            )
            return
        options = self._process_options_snapshot()
        if options is None:
            return
        active_keys = {
            self._item_key(job.item)
            for job in self.process_jobs
            if job.status in {"queued", "running"}
        }
        unique: list[cdz.CdzItem] = []
        duplicates: list[cdz.CdzItem] = []
        for item in items:
            if self._item_key(item) in active_keys:
                duplicates.append(item)
            else:
                unique.append(item)
        if duplicates:
            QMessageBox.information(
                self,
                "Фоновые задачи",
                "Уже выполняются или стоят в очереди:\n"
                + "\n".join(
                    f"• {item.subject} — {item.title}"
                    for item in duplicates
                ),
            )
        if not unique:
            return
        if not self._confirm_process_start(unique, options):
            return
        for item in unique:
            self._enqueue_process(item, options)
        self._start_queued_processes()
        self._append_log(
            f"Запущено фоновых задач: {len(unique)}. "
            "Следи за ними в колонке «Трей».\n"
        )
        self.statusBar().showMessage(
            f"Запущено в фоне: {len(unique)}. Список задач — в колонке «Трей»."
        )

    def on_cancel_queued_job(self, job_id: int) -> None:
        job = self._job_by_id(int(job_id))
        if job is None or job.status != "queued":
            return
        self.process_jobs = [
            candidate
            for candidate in self.process_jobs
            if candidate.job_id != job.job_id
        ]
        self._refresh_process_ui()
        self.statusBar().showMessage("Задача убрана из очереди")

    def on_retry_process_job(self, job_id: int) -> None:
        job = self._job_by_id(int(job_id))
        if job is None or job.status not in {"done", "error", "cancelled"}:
            return
        if self._item_key(job.item) in {
            self._item_key(candidate.item)
            for candidate in self.process_jobs
            if candidate.status in {"queued", "running"}
        }:
            QMessageBox.information(
                self, "Фоновые задачи", "Этот ЦДЗ уже выполняется."
            )
            return
        options = dict(job.options)
        if isinstance(options.get("existing_attempt"), dict):
            existing = dict(options["existing_attempt"])
            if job.save_path is not None and job.save_path.exists():
                try:
                    meta, attempt = cdz.load_attempt_file(job.save_path)
                except cdz.CdzError:
                    pass
                else:
                    existing["attempt"] = attempt
                    existing["already_answered"] = dict(
                        meta.get("answers") or {}
                    )
                    existing["save_path"] = str(job.save_path)
                    existing["challenge_id"] = (
                        job.challenge_id
                        or str(meta.get("challenge_id") or "")
                        or str(existing.get("challenge_id") or "")
                    )
            options["existing_attempt"] = existing
        if not self._confirm_process_start([job.item], options):
            return
        self._enqueue_process(job.item, options)
        self._start_queued_processes()
        self.statusBar().showMessage("Задача повторно запущена в фоне")

    def on_retry_process(self) -> None:
        job = self._preferred_process_job()
        if job is not None:
            self.on_retry_process_job(job.job_id)

    def on_remove_process(self) -> None:
        job = self._preferred_process_job()
        if job is not None and job.status == "queued":
            self.on_cancel_queued_job(job.job_id)

    def on_clear_processes(self) -> None:
        finished = {"done", "error", "cancelled"}
        removed = [
            job for job in self.process_jobs if job.status in finished
        ]
        if not removed:
            return
        self.process_jobs = [
            job for job in self.process_jobs if job.status not in finished
        ]
        self._refresh_process_ui()
        self.statusBar().showMessage("Завершённые задачи очищены")

    def on_open_process_attempt(self, job_id: Any = None) -> None:
        if isinstance(job_id, bool):
            job_id = None
        job = (
            self._job_by_id(int(job_id))
            if job_id is not None
            else self._preferred_process_job()
        )
        if job is None or job.save_path is None:
            return
        try:
            meta, attempt = cdz.load_attempt_file(job.save_path)
        except cdz.CdzError as exc:
            QMessageBox.warning(self, "Попытка", str(exc))
            return
        challenge_id = job.challenge_id or str(
            meta.get("challenge_id") or ""
        )
        self._set_attempt_state(
            item=job.item,
            player=None,
            challenge_id=challenge_id,
            save_path=job.save_path,
            meta=meta,
            attempt=attempt,
        )
        self._append_log(
            f"Открыта попытка фоновой задачи #{job.job_id}: "
            f"{job.save_path}\n"
        )
        self._restore_main_window()
        if self.simple_mode:
            self.output_tabs.setCurrentWidget(self.manual_group)
        else:
            self.output_tabs.setCurrentWidget(self.summary_edit)
        self.statusBar().showMessage("Попытка фоновой задачи открыта")

    def _schedule_progress_refresh(self) -> None:
        if not self.items:
            return
        if not self.auto_progress and not self.pending_progress:
            return
        if self._active_process_count() or (
            self.worker is not None and self.worker.isRunning()
        ):
            self.pending_progress = True
            return
        self.pending_progress = False
        self.progress_timer.start(600)

    def _maybe_refresh_progress(self) -> None:
        if self._active_process_count() or self.busy:
            self.pending_progress = True
            return
        if self.items:
            self.on_load_progress()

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
        if self._active_process_count():
            self.pending_progress = True
            self.statusBar().showMessage(
                "Дождись завершения фоновых задач, затем обновлю баллы."
            )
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
        self._apply_mode_visibility()
        self._update_controls()
        if hasattr(self, "simple_finish_hint"):
            self.simple_finish_hint.setText(
                "Когда ответы готовы, заверши тест:"
            )
        if self.attempt:
            self.output_tabs.setCurrentWidget(self.manual_group)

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
                "«Начать вручную» или открой сохранённую попытку."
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
        if self._item_key(item) in {
            self._item_key(candidate.item)
            for candidate in self.process_jobs
            if candidate.status in {"queued", "running"}
        }:
            QMessageBox.information(
                self,
                "ЦДЗ",
                "Этот ЦДЗ уже выполняется или стоит в очереди. "
                "Следи за задачей в колонке «Трей».",
            )
            return
        options = {"manual_start": True}
        if not self._confirm_process_start([item], options):
            return
        job = self._enqueue_process(item, options)
        self._start_queued_processes()
        self._append_log(
            "Ручная попытка добавлена в колонку «Трей» и запущена: "
            f"{job.title}.\n"
        )
        self.statusBar().showMessage(
            "Ручная попытка добавлена в колонку «Трей» и запущена."
        )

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
        answers_file = self.answers_file_edit.text().strip() or None
        if answers_file and not Path(answers_file).expanduser().exists():
            QMessageBox.warning(
                self, "Файл ответов", "Указанный файл не существует."
            )
            return

        if complete_mode == "yes" and not dry_run:
            answer = QMessageBox.question(
                self,
                "Завершить тест?",
                "Выбрано принудительное завершение (--complete yes). "
                "Попытка будет завершена, даже если не все задания "
                "решены. Продолжить?",
                QMessageBox.StandardButton.Yes
                | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return

        subject, title = self._subject_and_title()
        item = self.item
        if item is None:
            try:
                homework_id = int(str(self.challenge_id))
            except (TypeError, ValueError):
                homework_id = 0
            item = cdz.CdzItem(
                index=0,
                event_date="",
                subject=subject or "ЦДЗ",
                title=title or f"Попытка {self.challenge_id}",
                homework_entry_id=homework_id,
                material_uuid="",
            )
        if self._item_key(item) in {
            self._item_key(candidate.item)
            for candidate in self.process_jobs
            if candidate.status in {"queued", "running"}
        }:
            QMessageBox.information(
                self, "Фоновые задачи", "Этот ЦДЗ уже выполняется в фоне."
            )
            return

        reanswer = self.reanswer_cb.isChecked()
        already_answered = (
            {} if reanswer else dict(self.meta.get("answers") or {})
        )
        options = {
            "dry_run": dry_run,
            "complete_mode": complete_mode,
            "task_numbers": range_numbers,
            "duration_minutes": float(self.duration_spin.value()),
            "duration_jitter_minutes": float(self.jitter_spin.value()),
            "answers_file": answers_file,
            "text_answers": self.text_answers_cb.isChecked(),
            "no_platform": self.no_platform_cb.isChecked(),
            "no_save_answers": self.no_save_cb.isChecked(),
            "reanswer": reanswer,
            "existing_attempt": {
                "challenge_id": self.challenge_id,
                "attempt": self.attempt,
                "player": self.player,
                "save_path": str(self.save_path),
                "already_answered": already_answered,
            },
        }
        self._enqueue_process(item, options)
        self._start_queued_processes()
        self._append_log(
            f"Auto-прохождение текущей попытки запущено в фоне: "
            f"{subject} — {title}. Окно задачи — в колонке «Трей».\n"
        )
        self.statusBar().showMessage(
            "Auto-прохождение добавлено в колонку «Трей» и запущено в фоне."
        )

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
            "Завершить тест",
            "Завершить тест и отправить попытку на проверку?\n\n"
            "После этого ответы изменять будет нельзя.",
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
            self._append_log("Тест завершён, попытка отправлена на проверку.\n")
            if final_result:
                text = capture_output(
                    lambda: cdz.print_result_summary(final_result)
                )
                if text:
                    self._append_log(text + "\n")
            if hasattr(self, "simple_finish_hint"):
                self.simple_finish_hint.setText(
                    "Тест завершён ✓ Можно выбрать следующее ЦДЗ."
                )
            self.statusBar().showMessage(
                "Тест завершён — попытка отправлена на проверку."
            )

        self._run_job("Завершение теста…", job, done)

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
    # Закрытие окна и выход
    # ------------------------------------------------------------------

    def _has_running_worker(self) -> bool:
        return self.worker is not None and self.worker.isRunning()

    def _has_running_processes(self) -> bool:
        return any(
            thread.isRunning() for thread in self.process_threads.values()
        )

    def _shutdown_windows(self) -> None:
        self.quitting = True
        if hasattr(self, "tray_timer"):
            self.tray_timer.stop()
        for window in list(self.process_windows.values()):
            window.elapsed_timer.stop()
            window.hide()
        self.process_windows.clear()
        if self.tray is not None:
            self.tray.hide()

    def closeEvent(self, event: Any) -> None:
        if self.quitting:
            event.accept()
            return
        active_processes = (
            bool(self.process_threads) or self._queued_process_count() > 0
        )
        busy = self._has_running_worker() or self._has_running_processes()
        if self.tray is not None and (active_processes or busy):
            self._hidden_to_tray = True
            self.hide()
            self._update_tray_visibility()
            event.ignore()
            return
        if busy:
            QMessageBox.information(
                self,
                "Операция выполняется",
                "Дождись завершения текущей операции и фоновых задач, "
                "чтобы не прервать отправку ответов.",
            )
            event.ignore()
            return
        queued = self._queued_process_count()
        if queued:
            answer = QMessageBox.question(
                self,
                "Очередь задач",
                f"В очереди осталось задач: {queued}. "
                "Закрыть приложение и отменить их?",
                QMessageBox.StandardButton.Yes
                | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        self._shutdown_windows()
        event.accept()

    def quit_application(self) -> None:
        if self._has_running_worker() or self._has_running_processes():
            self._restore_main_window()
            QMessageBox.information(
                self,
                "Операция выполняется",
                "Дождись завершения фоновых задач и текущей операции, "
                "чтобы не прервать отправку ответов. Затем выбери «Выйти» "
                "в трее ещё раз.",
            )
            return
        queued = self._queued_process_count()
        if queued:
            self._restore_main_window()
            answer = QMessageBox.question(
                self,
                "Очередь задач",
                f"В очереди осталось задач: {queued}. "
                "Выйти и отменить их?",
                QMessageBox.StandardButton.Yes
                | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._shutdown_windows()
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

def main() -> int:
    has_stderr = sys.stderr is not None
    cdz.configure_console()
    install_output_router()
    cdz.setup_logging(
        "INFO",
        console=has_stderr,
    )
    app = QApplication(sys.argv)
    app.setApplicationName("CDZ Mesh")
    app.setApplicationVersion(cdz.__version__)
    app.setOrganizationName(SETTINGS_ORG)
    app.setStyle("Fusion")
    window = MainWindow()
    window.show()
    if not cdz.get_env("MESH_TOKEN"):
        QTimer.singleShot(250, window.on_open_settings)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
