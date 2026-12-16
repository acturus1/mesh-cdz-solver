"""Тесты флага ``list --progress`` без реальной сети."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import cdz  # noqa: E402


def make_item() -> cdz.CdzItem:
    return cdz.CdzItem(
        index=1,
        event_date="2026-12-16",
        subject="Математика",
        title="Домашний тест",
        homework_entry_id=123,
        material_uuid="material-1",
    )


def make_summary(status: str = "completed") -> dict:
    completed = status == "completed"
    return {
        "status": status,
        "status_text": "выполнено" if completed else "открыта",
        "attempts_used": 1,
        "attempts_max": 2,
        "best_got": 9 if completed else None,
        "best_max": 10 if completed else None,
        "last_got": 9 if completed else None,
        "last_max": 10 if completed else None,
        "completed_count": 1 if completed else 0,
        "open_count": 0 if completed else 1,
    }


class ProgressColumnsTest(unittest.TestCase):
    def test_completed_summary(self) -> None:
        attempts, score, status = cdz.progress_columns(make_summary())
        self.assertEqual(attempts, "1/2")
        self.assertEqual(score, "9/10")
        self.assertEqual(status, "выполнено")

    def test_open_summary_without_score(self) -> None:
        attempts, score, status = cdz.progress_columns(
            make_summary("open")
        )
        self.assertEqual(attempts, "1/2")
        self.assertEqual(score, "—")
        self.assertEqual(status, "открыта")

    def test_unknown_summary(self) -> None:
        self.assertEqual(
            cdz.progress_columns(None),
            ("—", "—", "нет данных"),
        )

    def test_last_score_is_fallback(self) -> None:
        summary = make_summary()
        summary["best_got"] = None
        summary["best_max"] = None
        attempts, score, status = cdz.progress_columns(summary)
        self.assertEqual(score, "9/10")
        self.assertEqual(attempts, "1/2")
        self.assertEqual(status, "выполнено")


class PrintCdzListTest(unittest.TestCase):
    def test_plain_list_has_no_progress_columns(self) -> None:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            cdz.print_cdz_list([make_item()])
        output = buffer.getvalue()
        self.assertIn("Домашний тест", output)
        self.assertNotIn("Баллы", output)

    def test_progress_columns_are_printed(self) -> None:
        progress = {(123, "material-1"): make_summary()}
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            cdz.print_cdz_list([make_item()], progress)
        output = buffer.getvalue()
        self.assertIn("Попытки", output)
        self.assertIn("Баллы", output)
        self.assertIn("9/10", output)
        self.assertIn("выполнено", output)


class CmdListProgressTest(unittest.TestCase):
    @staticmethod
    def _args(**overrides) -> mock.Mock:
        values = {"json": True, "progress": True, "workers": 4}
        values.update(overrides)
        return mock.Mock(**values)

    def _run_json(self, *, auth_error: Exception | None = None) -> dict:
        progress = {(123, "material-1"): make_summary()}
        patches = [
            mock.patch.object(
                cdz, "load_config", return_value=mock.Mock(token="token")
            ),
            mock.patch.object(
                cdz, "make_session", return_value=object()
            ),
            mock.patch.object(
                cdz,
                "resolve_period",
                return_value=(date(2026, 12, 1), date(2026, 12, 31)),
            ),
            mock.patch.object(cdz, "collect_cdz", return_value=[make_item()]),
            mock.patch.object(
                cdz, "authenticate_uchebnik", return_value=object()
            ),
            mock.patch.object(
                cdz, "collect_cdz_progress", return_value=progress
            ),
        ]
        if auth_error is not None:
            patches[4] = mock.patch.object(
                cdz, "authenticate_uchebnik", side_effect=auth_error
            )
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            with (
                contextlib.redirect_stdout(stdout),
                contextlib.redirect_stderr(stderr),
            ):
                code = cdz.cmd_list(self._args())
        self.assertEqual(code, 0)
        return json.loads(stdout.getvalue())

    def test_json_includes_progress(self) -> None:
        payload = self._run_json()
        progress = payload[0]["progress"]
        self.assertEqual(progress["status"], "completed")
        self.assertEqual(progress["best_got"], 9)
        self.assertEqual(progress["best_max"], 10)
        self.assertEqual(progress["attempts_used"], 1)
        self.assertEqual(progress["attempts_max"], 2)

    def test_json_survives_progress_failure(self) -> None:
        payload = self._run_json(auth_error=RuntimeError("нет доступа"))
        self.assertEqual(payload[0]["title"], "Домашний тест")
        self.assertIsNone(payload[0]["progress"])

    def test_progress_not_requested_is_absent_from_json(self) -> None:
        stdout = io.StringIO()
        with (
            mock.patch.object(
                cdz, "load_config", return_value=mock.Mock(token="token")
            ),
            mock.patch.object(cdz, "make_session", return_value=object()),
            mock.patch.object(
                cdz,
                "resolve_period",
                return_value=(date(2026, 12, 1), date(2026, 12, 31)),
            ),
            mock.patch.object(
                cdz, "collect_cdz", return_value=[make_item()]
            ),
            mock.patch.object(
                cdz, "authenticate_uchebnik"
            ) as auth,
            contextlib.redirect_stdout(stdout),
        ):
            code = cdz.cmd_list(self._args(progress=False))

        self.assertEqual(code, 0)
        auth.assert_not_called()
        payload = json.loads(stdout.getvalue())
        self.assertNotIn("progress", payload[0])


if __name__ == "__main__":
    unittest.main()
