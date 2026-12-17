"""Офлайн-тесты подключения к незавершённой попытке ЦДЗ."""

from __future__ import annotations

import builtins
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import cdz  # noqa: E402


def make_item() -> cdz.CdzItem:
    return cdz.CdzItem(
        index=1,
        event_date="2026-12-18",
        subject="География",
        title="Города и сельские поселения",
        homework_entry_id=156586744,
        material_uuid="material-1",
    )


def make_attempt(
    attempt_id: int = 428287623,
    *,
    with_answers: bool = True,
) -> dict:
    task3_answer = (
        {"@answer_type": "answer/single", "id": "opt-3"}
        if with_answers else None
    )
    return {
        "challenge_attempt_id": attempt_id,
        "challenge_attempt_started_at": "2026-12-17T20:00:00Z",
        "challenge_test_groups": [
            {
                "test_group_num": 0,
                "challenge_tasks": [
                    {
                        "id": 802670212,
                        "task_order": 0,
                        "answer": {"type": "answer/match"},
                        "user_answer": (
                            {"match": {"src": ["dst"]}}
                            if with_answers else None
                        ),
                    },
                    {
                        "id": 802670213,
                        "task_order": 1,
                        "answer": {"type": "answer/single"},
                        "user_answer": (
                            {"@answer_type": "answer/single", "id": "opt-1"}
                            if with_answers else None
                        ),
                    },
                    {
                        "id": 802670214,
                        "task_order": 2,
                        "answer": {"type": "answer/single"},
                        "user_answer": task3_answer,
                    },
                ],
            }
        ],
    }


class FormatAnswersCountTest(unittest.TestCase):
    def test_russian_plural_forms(self) -> None:
        expected = {
            0: "0 ответов",
            1: "1 ответ",
            2: "2 ответа",
            4: "4 ответа",
            5: "5 ответов",
            11: "11 ответов",
            21: "21 ответ",
            22: "22 ответа",
            25: "25 ответов",
        }
        for count, text in expected.items():
            with self.subTest(count=count):
                self.assertEqual(cdz.format_answers_count(count), text)


class ExtractAttemptAnswersTest(unittest.TestCase):
    def test_extracts_saved_answers_and_adds_answer_type(self) -> None:
        answers = cdz.extract_attempt_answers(make_attempt())
        self.assertEqual(
            set(answers),
            {"802670212", "802670213", "802670214"},
        )
        self.assertEqual(
            answers["802670212"],
            {
                "@answer_type": "answer/match",
                "match": {"src": ["dst"]},
            },
        )
        self.assertEqual(
            answers["802670213"],
            {"@answer_type": "answer/single", "id": "opt-1"},
        )

    def test_empty_attempt_has_no_answers(self) -> None:
        self.assertEqual(
            cdz.extract_attempt_answers(
                make_attempt(with_answers=False)
            ),
            {},
        )


class ConfirmOpenAttemptTest(unittest.TestCase):
    def test_prompt_shows_count_and_default_enter_continues(self) -> None:
        stdout = io.StringIO()
        with mock.patch.object(
            builtins, "input", return_value=""
        ) as input_mock, contextlib.redirect_stdout(stdout):
            result = cdz.confirm_continue_open_attempt(
                428287623, 2, 10, "2026-12-17T20:00:00Z"
            )
        self.assertTrue(result)
        output = stdout.getvalue()
        self.assertIn(
            "Найдена незавершённая попытка #428287623", output
        )
        self.assertIn("введено 2 ответа из 10", output)
        prompt = input_mock.call_args.args[0]
        self.assertIn("Продолжить запущенную попытку", prompt)
        self.assertIn("введено 2 ответа", prompt)

    def test_invalid_answer_repeats_prompt(self) -> None:
        stdout = io.StringIO()
        with mock.patch.object(
            builtins, "input", side_effect=["maybe", "y"]
        ), contextlib.redirect_stdout(stdout):
            result = cdz.confirm_continue_open_attempt(
                1, 0, 10
            )
        self.assertTrue(result)
        self.assertIn("Введи «y»", stdout.getvalue())

    def test_no_declines_continuation(self) -> None:
        stdout = io.StringIO()
        with mock.patch.object(
            builtins, "input", return_value="n"
        ), contextlib.redirect_stdout(stdout):
            result = cdz.confirm_continue_open_attempt(
                1, 5, 10
            )
        self.assertFalse(result)
        self.assertIn("введено 5 ответов", stdout.getvalue())


class ResumeOpenAttemptTest(unittest.TestCase):
    def _info(self, open_id=428287623) -> dict:
        return {
            "last_attempt_id": open_id,
            "last_attempt_started_at": "2026-12-17T20:00:00Z",
            "number_of_attempt": 1,
        }

    def test_no_open_attempt_does_not_call_start_attempt(self) -> None:
        with mock.patch.object(cdz, "start_attempt") as start:
            status, attempt, answers = cdz.resume_open_attempt_if_present(
                object(), object(), "156586744", {}, {"last_attempt_id": None}
            )
        self.assertEqual(status, "none")
        self.assertIsNone(attempt)
        self.assertEqual(answers, {})
        start.assert_not_called()

    def test_resumes_same_attempt_and_returns_saved_answers(self) -> None:
        attempt = make_attempt()
        stdout = io.StringIO()
        with mock.patch.object(
            cdz, "start_attempt", return_value=attempt
        ) as start, mock.patch.object(
            builtins, "input", return_value="y"
        ), contextlib.redirect_stdout(stdout):
            status, returned, answers = cdz.resume_open_attempt_if_present(
                object(), object(), "156586744", {"context": "ctx"},
                self._info(),
            )
        self.assertEqual(status, "resumed")
        self.assertIs(returned, attempt)
        self.assertEqual(len(answers), 3)
        start.assert_called_once()
        self.assertIn("Продолжаю запущенную попытку #428287623", stdout.getvalue())

    def test_decline_returns_cancelled(self) -> None:
        attempt = make_attempt()
        stdout = io.StringIO()
        with mock.patch.object(
            cdz, "start_attempt", return_value=attempt
        ), mock.patch.object(
            builtins, "input", return_value="n"
        ), contextlib.redirect_stdout(stdout):
            status, returned, answers = cdz.resume_open_attempt_if_present(
                object(), object(), "156586744", {}, self._info()
            )
        self.assertEqual(status, "cancelled")
        self.assertIs(returned, attempt)
        self.assertEqual(len(answers), 3)

    def test_race_with_closed_attempt_reports_new_attempt(self) -> None:
        attempt = make_attempt(555)
        stdout = io.StringIO()
        with mock.patch.object(
            cdz, "start_attempt", return_value=attempt
        ), contextlib.redirect_stdout(stdout):
            status, returned, answers = cdz.resume_open_attempt_if_present(
                object(), object(), "156586744", {}, self._info()
            )
        self.assertEqual(status, "new")
        self.assertIs(returned, attempt)
        self.assertEqual(answers, {})
        self.assertIn("уже закрыта", stdout.getvalue())


class SaveRecoveredAttemptTest(unittest.TestCase):
    def test_merges_local_and_server_answers_and_overwrites_stale(self) -> None:
        item = make_item()
        attempt = make_attempt()
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(cdz, "ROOT", Path(tmp)):
                path = cdz.save_attempt(
                    item,
                    "156586744",
                    attempt,
                    answers={
                        "802670212": {
                            "@answer_type": "answer/match",
                            "match": {"old": ["value"]},
                        },
                        "local-only": {
                            "@answer_type": "answer/single",
                            "id": "local",
                        },
                    },
                )
                saved_path, answers = cdz.save_attempt_with_recovered_answers(
                    item,
                    "156586744",
                    attempt,
                    cdz.extract_attempt_answers(attempt),
                )
                meta, loaded = cdz.load_attempt_file(saved_path)

        self.assertEqual(saved_path, path)
        self.assertEqual(len(answers), 4)
        self.assertEqual(answers["802670212"]["match"], {"src": ["dst"]})
        self.assertIn("local-only", answers)
        self.assertEqual(meta["answers"], answers)
        self.assertEqual(loaded["challenge_attempt_id"], 428287623)


class CommandAttemptFlowTest(unittest.TestCase):
    def _run_solve(self, *, info: dict, attempt: dict, user_input: str):
        item = make_item()
        parser = cdz.build_parser()
        args = parser.parse_args(["solve", "--index", "1"])
        auth = object()
        session = object()
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.object(cdz, "ROOT", Path(tmp)),
                mock.patch.object(
                    cdz, "load_config",
                    return_value=mock.Mock(token="token"),
                ),
                mock.patch.object(cdz, "make_session", return_value=session),
                mock.patch.object(cdz, "collect_cdz", return_value=[item]),
                mock.patch.object(cdz, "print_cdz_list"),
                mock.patch.object(
                    cdz, "resolve_player_url",
                    return_value={"challenge_id": "156586744"},
                ),
                mock.patch.object(
                    cdz, "authenticate_uchebnik", return_value=auth
                ),
                mock.patch.object(
                    cdz, "get_challenge_info", return_value=info
                ),
                mock.patch.object(
                    cdz, "start_attempt", return_value=attempt
                ) as start,
                mock.patch.object(cdz, "run_attempt") as run,
                mock.patch.object(
                    builtins, "input", return_value=user_input
                ),
                contextlib.redirect_stdout(io.StringIO()) as out,
            ):
                code = cdz.cmd_solve(args)
                saved_files = [
                    json.loads(file.read_text(encoding="utf-8"))
                    for file in (Path(tmp) / "attempts").glob("*.json")
                ]
        return code, start, run, out.getvalue(), saved_files

    def test_solve_continues_open_attempt_with_entered_count(self) -> None:
        info = {
            "task_total_count": 3,
            "number_of_attempt": 1,
            "last_attempt_id": 428287623,
            "last_attempt_started_at": "2026-12-17T20:00:00Z",
        }
        attempt = make_attempt()
        code, start, run, output, saved_files = self._run_solve(
            info=info, attempt=attempt, user_input="y"
        )
        self.assertEqual(code, 0)
        start.assert_called_once()
        run.assert_called_once()
        args, kwargs = run.call_args
        self.assertEqual(args[2], attempt)
        self.assertEqual(len(kwargs["already_answered"]), 3)
        self.assertEqual(len(saved_files), 1)
        payload = saved_files[0]
        self.assertEqual(len(payload["_meta"]["answers"]), 3)
        self.assertIn("введено 3 ответа", output)
        self.assertIn("Продолжаю запущенную попытку #428287623", output)
        self.assertNotIn("Начинаю новую попытку", output)

    def test_solve_decline_leaves_attempt_open_without_saving(self) -> None:
        info = {"last_attempt_id": 428287623}
        attempt = make_attempt()
        code, start, run, output, saved_files = self._run_solve(
            info=info, attempt=attempt, user_input="n"
        )
        self.assertEqual(code, 0)
        start.assert_called_once()
        run.assert_not_called()
        self.assertEqual(saved_files, [])
        self.assertIn("оставлена открытой", output)

    def test_solve_without_open_attempt_starts_new(self) -> None:
        info = {
            "task_total_count": 3,
            "number_of_attempt": 0,
            "last_attempt_id": None,
        }
        attempt = make_attempt(555, with_answers=False)
        code, start, run, output, saved_files = self._run_solve(
            info=info, attempt=attempt, user_input=""
        )
        self.assertEqual(code, 0)
        start.assert_called_once()
        run.assert_called_once()
        args, kwargs = run.call_args
        self.assertEqual(args[2], attempt)
        self.assertEqual(kwargs["already_answered"], {})
        self.assertIn("Начинаю новую попытку", output)
        self.assertEqual(len(saved_files), 1)

    def _run_auto(self, *, info: dict, attempt: dict, user_input: str):
        item = make_item()
        parser = cdz.build_parser()
        args = parser.parse_args(["auto", "--index", "1"])
        auth = object()
        session = object()
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.object(cdz, "ROOT", Path(tmp)),
                mock.patch.object(
                    cdz, "load_config",
                    return_value=mock.Mock(token="token"),
                ),
                mock.patch.object(cdz, "make_session", return_value=session),
                mock.patch.object(cdz, "collect_cdz", return_value=[item]),
                mock.patch.object(cdz, "print_cdz_list"),
                mock.patch.object(
                    cdz, "resolve_player_url",
                    return_value={"challenge_id": "156586744"},
                ),
                mock.patch.object(
                    cdz, "authenticate_uchebnik", return_value=auth
                ),
                mock.patch.object(
                    cdz, "get_challenge_info", return_value=info
                ),
                mock.patch.object(
                    cdz, "start_attempt", return_value=attempt
                ) as start,
                mock.patch.object(cdz, "run_auto") as run,
                mock.patch.object(
                    builtins, "input", return_value=user_input
                ),
                contextlib.redirect_stdout(io.StringIO()) as out,
            ):
                code = cdz.cmd_auto(args)
                saved_files = [
                    json.loads(file.read_text(encoding="utf-8"))
                    for file in (Path(tmp) / "attempts").glob("*.json")
                ]
        return code, start, run, out.getvalue(), saved_files

    def test_auto_continues_open_attempt_with_entered_count(self) -> None:
        info = {
            "task_total_count": 3,
            "number_of_attempt": 1,
            "last_attempt_id": 428287623,
        }
        attempt = make_attempt()
        code, start, run, output, saved_files = self._run_auto(
            info=info, attempt=attempt, user_input="y"
        )
        self.assertEqual(code, 0)
        start.assert_called_once()
        run.assert_called_once()
        kwargs = run.call_args.kwargs
        self.assertEqual(kwargs["attempt"], attempt)
        self.assertEqual(len(kwargs["already_answered"]), 3)
        self.assertIsNotNone(kwargs["save_path"])
        self.assertEqual(len(saved_files), 1)
        self.assertIn("введено 3 ответа", output)

    def test_auto_decline_does_not_run_or_save(self) -> None:
        code, start, run, output, saved_files = self._run_auto(
            info={"last_attempt_id": 428287623},
            attempt=make_attempt(),
            user_input="n",
        )
        self.assertEqual(code, 0)
        start.assert_called_once()
        run.assert_not_called()
        self.assertEqual(saved_files, [])
        self.assertIn("оставлена открытой", output)

    def test_auto_without_open_attempt_keeps_lazy_start(self) -> None:
        info = {
            "task_total_count": 3,
            "number_of_attempt": 0,
            "last_attempt_id": None,
        }
        code, start, run, output, saved_files = self._run_auto(
            info=info,
            attempt=make_attempt(with_answers=False),
            user_input="",
        )
        self.assertEqual(code, 0)
        start.assert_not_called()
        run.assert_called_once()
        kwargs = run.call_args.kwargs
        self.assertIsNone(kwargs["attempt"])
        self.assertEqual(kwargs["already_answered"], {})
        self.assertEqual(saved_files, [])


class FetchCdzProgressOpenTest(unittest.TestCase):
    def test_progress_uses_info_to_mark_unfinished_attempt_open(self) -> None:
        overview = {
            "attempts": [],
            "context_id": 1,
            "used_amount_attempt": 0,
            "max_amount_attempt": 0,
        }
        info = {
            "last_attempt_id": 428287623,
            "last_attempt_started_at": "2026-12-17T20:00:00Z",
            "number_of_attempt": 1,
        }
        item = make_item()
        with (
            mock.patch.object(
                cdz, "resolve_player_url",
                return_value={"challenge_id": "156586744"},
            ),
            mock.patch.object(
                cdz, "fetch_my_attempts_overview", return_value=overview
            ),
            mock.patch.object(
                cdz, "get_challenge_info", return_value=info
            ),
        ):
            summary = cdz.fetch_cdz_progress(
                object(), mock.Mock(token="t"), object(), item
            )

        self.assertEqual(summary["status"], "open")
        self.assertEqual(summary["status_text"], "открыта")
        self.assertEqual(summary["open_count"], 1)
        self.assertEqual(summary["open_attempt_id"], 428287623)
        self.assertEqual(summary["attempts_used"], 1)

    def test_progress_without_open_attempt_keeps_completed_status(self) -> None:
        overview = {
            "attempts": [
                {
                    "attempt_id": 100,
                    "attempt_num": 1,
                    "complete_attempt": "2026-12-17T20:00:00Z",
                    "got_score": 9,
                    "max_score": 10,
                }
            ],
            "context_id": 1,
            "used_amount_attempt": 1,
            "max_amount_attempt": 2,
        }
        info = {
            "last_attempt_id": None,
            "number_of_attempt": 1,
        }
        with (
            mock.patch.object(
                cdz, "resolve_player_url",
                return_value={"challenge_id": "156586744"},
            ),
            mock.patch.object(
                cdz, "fetch_my_attempts_overview", return_value=overview
            ),
            mock.patch.object(
                cdz, "get_challenge_info", return_value=info
            ),
        ):
            summary = cdz.fetch_cdz_progress(
                object(), mock.Mock(token="t"), object(), make_item()
            )

        self.assertEqual(summary["status"], "completed")
        self.assertEqual(summary["open_count"], 0)
        self.assertIsNone(summary["open_attempt_id"])
        self.assertEqual(summary["attempts_used"], 1)
        self.assertEqual(summary["best_got"], 9)


if __name__ == "__main__":
    unittest.main()
