"""Офлайн-тесты диагностики preview-ответов без реальной сети."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import time
import unittest
import urllib.parse
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import cdz  # noqa: E402


def make_auth() -> cdz.UchebnikSession:
    return cdz.UchebnikSession(
        token="preview-token",
        profile_id="profile-1",
        user_id="user-1",
    )


def make_real_task() -> dict:
    return {
        "id": 802670213,
        "answer": {
            "type": "answer/single",
            "options": [
                {"id": "opt-1"},
                {"id": "opt-2"},
            ],
        },
    }


def make_result(
    *,
    feedback: dict | None = None,
    right_answer: dict | None = None,
) -> dict:
    task: dict = {
        "id": 802670213,
        "answer": {
            "type": "answer/single",
            "right_answer": right_answer or {"id": None},
            "reference_right_answer": None,
        },
        "answer_feedback": feedback or {"type": "JUST_CORRECTNESS"},
    }
    return {"results": [{"challenge_tasks": [task]}]}


class AnswerValueTest(unittest.TestCase):
    def test_stub_values_are_empty(self) -> None:
        for value in (
            None,
            "",
            "   ",
            [],
            {},
            {"id": None},
            {"ids": []},
            {"match": {}},
            {"@answer_type": "answer/single", "id": None},
        ):
            with self.subTest(value=value):
                self.assertFalse(cdz._has_answer_value(value))

    def test_real_values_are_detected(self) -> None:
        for value in (
            "opt-1",
            0,
            {"id": "opt-1"},
            {"number": [0]},
            {"cells": {"1": {"0": ["3"]}}},
        ):
            with self.subTest(value=value):
                self.assertTrue(cdz._has_answer_value(value))


class ExtractPreviewAnswersTest(unittest.TestCase):
    def test_extracts_feedback_correct_answer(self) -> None:
        tasks = {"802670213": make_real_task()}
        result = make_result(
            feedback={
                "type": "SHOW_CORRECT_ANSWER",
                "correctness": "INCORRECT",
                "correct_answer": {"id": "opt-2"},
            }
        )
        self.assertEqual(
            cdz.extract_preview_answers(result, tasks),
            {
                "802670213": {
                    "@answer_type": "answer/single",
                    "id": "opt-2",
                }
            },
        )

    def test_falls_back_to_right_answer(self) -> None:
        tasks = {"802670213": make_real_task()}
        result = make_result(right_answer={"id": "opt-1"})
        self.assertEqual(
            cdz.extract_preview_answers(result, tasks),
            {
                "802670213": {
                    "@answer_type": "answer/single",
                    "id": "opt-1",
                }
            },
        )

    def test_stub_right_answer_is_ignored_silently(self) -> None:
        tasks = {"802670213": make_real_task()}
        output = io.StringIO()
        with redirect_stdout(output):
            answers = cdz.extract_preview_answers(
                make_result(), tasks
            )
        self.assertEqual(answers, {})
        self.assertEqual(output.getvalue(), "")

    def test_invalid_primary_answer_prints_reason(self) -> None:
        tasks = {"802670213": make_real_task()}
        result = make_result(
            feedback={
                "type": "SHOW_CORRECT_ANSWER",
                "correct_answer": {"id": "missing-option"},
            }
        )
        output = io.StringIO()
        with redirect_stdout(output):
            answers = cdz.extract_preview_answers(result, tasks)
        self.assertEqual(answers, {})
        self.assertIn("Preview-ответ для задания 802670213", output.getvalue())

    def test_extracts_alternate_result_shapes(self) -> None:
        tasks = {"802670213": make_real_task()}
        shapes = (
            {
                "challenge_tasks": [
                    {
                        "challenge_task_id": "802670213",
                        "right_answer": {"id": "opt-2"},
                    }
                ]
            },
            [
                {
                    "task_id": 802670213,
                    "answer_feedback": {
                        "type": "SHOW_CORRECT_ANSWER",
                        "correct_answer": {"id": "opt-2"},
                    },
                }
            ],
            {
                "results": [
                    {
                        "challenge_task_id": "802670213",
                        "answer": {"right_answer": {"id": "opt-2"}},
                    }
                ]
            },
        )
        for result in shapes:
            with self.subTest(result=result):
                answers = cdz.extract_preview_answers(result, tasks)
                self.assertEqual(
                    answers,
                    {
                        "802670213": {
                            "@answer_type": "answer/single",
                            "id": "opt-2",
                        }
                    },
                )


class SummarizePreviewResultTest(unittest.TestCase):
    def test_summary_has_feedback_types_without_answers(self) -> None:
        result = {
            "results": [
                {
                    "challenge_tasks": [
                        {
                            "id": 1,
                            "answer_feedback": {
                                "type": "JUST_CORRECTNESS",
                                "correct_answer": {"id": "secret"},
                            },
                        },
                        {
                            "id": 2,
                            "answer_feedback": {
                                "type": "SHOW_CORRECT_ANSWER",
                                "correct_answer": {"id": "secret"},
                            },
                        },
                    ]
                }
            ]
        }
        summary = cdz.summarize_preview_result(result)
        self.assertIn("заданий 2", summary)
        self.assertIn("JUST_CORRECTNESS×1", summary)
        self.assertIn("SHOW_CORRECT_ANSWER×1", summary)
        self.assertIn("correct_answer: 2", summary)
        self.assertNotIn("secret", summary)

    def test_unavailable_result(self) -> None:
        self.assertEqual(
            cdz.summarize_preview_result(None), "результат недоступен"
        )

    def test_unknown_shape_lists_top_level_keys(self) -> None:
        summary = cdz.summarize_preview_result({"tasks": []})
        self.assertIn("0 заданий", summary)
        self.assertIn("tasks", summary)


class PreviewTargetTest(unittest.TestCase):
    def _response(self, status: int, location: str = "") -> SimpleNamespace:
        return SimpleNamespace(
            status_code=status,
            headers={"Location": location} if location else {},
        )

    def test_redirect_params_are_preserved_for_player(self) -> None:
        query = urllib.parse.urlencode(
            {
                "actor": '{"objectType":"Agent"}',
                "registration": "reg-1",
                "activityId": (
                    "https://uchebnik.mos.ru/exam/challenge/157396635"
                ),
                "context": "ctx.jwt",
                "mode": "preview_olympiad",
            }
        )
        location = f"/exam/challenge/157396635?{query}"
        session = mock.MagicMock()
        session.get.return_value = self._response(302, location)
        auth = make_auth()
        with mock.patch.object(cdz, "ensure_uchebnik_token"):
            target = cdz.create_preview_target(session, auth, "494976")

        self.assertIsNotNone(target)
        preview_id, player = target
        self.assertEqual(preview_id, "157396635")
        self.assertEqual(player["actor"], '{"objectType":"Agent"}')
        self.assertEqual(player["registration"], "reg-1")
        self.assertEqual(
            player["activityId"],
            "https://uchebnik.mos.ru/exam/challenge/157396635",
        )
        self.assertEqual(player["context"], "ctx.jwt")
        args, kwargs = session.get.call_args
        self.assertEqual(args[0], cdz.PREVIEW_URL.format(spec_id=494976))
        self.assertEqual(kwargs["params"], {"mode": cdz.PREVIEW_MODE})
        self.assertFalse(kwargs["allow_redirects"])

    def test_preview_mode_override_is_sent(self) -> None:
        query = urllib.parse.urlencode({"mode": "default", "actor": "a"})
        location = f"/exam/challenge/157396635?{query}"
        session = mock.MagicMock()
        session.get.return_value = self._response(302, location)
        with mock.patch.object(cdz, "ensure_uchebnik_token"):
            target = cdz.create_preview_target(
                session, make_auth(), "494976", preview_mode="default"
            )

        self.assertIsNotNone(target)
        self.assertEqual(target[0], "157396635")
        _args, kwargs = session.get.call_args
        self.assertEqual(kwargs["params"], {"mode": "default"})

    def test_unknown_preview_mode_is_rejected_before_request(self) -> None:
        session = mock.MagicMock()
        with mock.patch.object(cdz, "ensure_uchebnik_token") as ensure:
            with self.assertRaises(cdz.CdzError):
                cdz.create_preview_target(
                    session, make_auth(), "494976", preview_mode="bad"
                )
        ensure.assert_not_called()
        session.get.assert_not_called()

    def test_start_preview_attempt_uses_parsed_player(self) -> None:
        player = {
            "actor": "actor-1",
            "registration": "reg-1",
            "activityId": "https://uchebnik.mos.ru/exam/challenge/1",
            "context": "ctx.jwt",
        }
        with mock.patch.object(
            cdz, "start_attempt", return_value={"id": 1}
        ) as start:
            cdz.start_preview_attempt(
                object(), make_auth(), "1", player
            )
        args = start.call_args.args
        self.assertEqual(args[2], "1")
        self.assertEqual(args[3], player)

    def test_start_preview_attempt_keeps_defaults_without_params(self) -> None:
        with mock.patch.object(
            cdz, "start_attempt", return_value={"id": 1}
        ) as start:
            cdz.start_preview_attempt(object(), make_auth(), "42")
        payload = start.call_args.args[3]
        self.assertEqual(payload["actor"], "")
        self.assertEqual(payload["registration"], "")
        self.assertEqual(payload["context"], "")
        self.assertEqual(
            payload["activityId"],
            "https://uchebnik.mos.ru/exam/challenge/42",
        )


class FetchPreviewAnswersRetryTest(unittest.TestCase):
    def test_retries_until_answers_appear(self) -> None:
        good_result = make_result(
            feedback={
                "type": "SHOW_CORRECT_ANSWER",
                "correct_answer": {"id": "opt-2"},
            }
        )
        tasks = {"802670213": make_real_task()}
        with (
            mock.patch.object(
                cdz,
                "fetch_attempt_result",
                side_effect=[None, good_result],
            ) as fetch,
            mock.patch.object(
                cdz, "fetch_task_answers", return_value=None
            ) as fallback,
            mock.patch.object(cdz.time, "sleep") as sleep,
        ):
            answers, result, summary = (
                cdz.fetch_preview_answers_with_retry(
                    object(), make_auth(), "157396635", 428299999,
                    tasks, retries=3, retry_delay=0.5,
                )
            )

        self.assertEqual(answers["802670213"]["id"], "opt-2")
        self.assertEqual(result, good_result)
        self.assertIn("correct_answer: 1", summary)
        self.assertEqual(fetch.call_count, 2)
        fallback.assert_called_once()
        sleep.assert_called_once_with(0.5)

    def test_reports_feedback_types_when_no_answers(self) -> None:
        result = make_result()
        tasks = {"802670213": make_real_task()}
        with (
            mock.patch.object(
                cdz, "fetch_attempt_result", return_value=result
            ),
            mock.patch.object(
                cdz, "fetch_task_answers", return_value=None
            ) as fallback,
            mock.patch.object(cdz.time, "sleep"),
        ):
            answers, _result, summary = (
                cdz.fetch_preview_answers_with_retry(
                    object(), make_auth(), "157396635", 428299999,
                    tasks, retries=3, retry_delay=0.1,
                )
            )

        self.assertEqual(answers, {})
        self.assertIn("JUST_CORRECTNESS×1", summary)
        self.assertIn("correct_answer: 0", summary)
        self.assertEqual(fallback.call_count, 3)

    def test_falls_back_to_task_answers_when_preview_hides_answers(
        self,
    ) -> None:
        hidden = make_result()
        fallback_result = {
            "challenge_tasks": [
                {
                    "challenge_task_id": 802670213,
                    "right_answer": {"id": "opt-1"},
                }
            ]
        }
        tasks = {"802670213": make_real_task()}
        with (
            mock.patch.object(
                cdz, "fetch_attempt_result", return_value=hidden
            ) as primary,
            mock.patch.object(
                cdz,
                "fetch_task_answers",
                return_value=fallback_result,
            ) as fallback,
            mock.patch.object(cdz.time, "sleep"),
        ):
            answers, result, summary = (
                cdz.fetch_preview_answers_with_retry(
                    object(), make_auth(), "157396635", 428299999,
                    tasks, retries=3, retry_delay=0.1,
                )
            )

        self.assertEqual(answers["802670213"]["id"], "opt-1")
        self.assertEqual(result, fallback_result)
        self.assertIn("right_answer: 1", summary)
        primary.assert_called_once()
        fallback.assert_called_once()


class SubmitAnswerFeedbackTest(unittest.TestCase):
    def test_returns_parsed_feedback_json(self) -> None:
        session = mock.MagicMock()
        session.post.return_value = SimpleNamespace(
            status_code=200,
            ok=True,
            text=(
                '{"type":"SHOW_CORRECT_ANSWER","correctness":"INCORRECT",'
                '"correct_answer":{"id":"opt-2"}}'
            ),
        )
        with mock.patch.object(cdz, "ensure_uchebnik_token"):
            ok, feedback = cdz.submit_answer_with_feedback(
                session,
                make_auth(),
                802670213,
                777,
                {"@answer_type": "answer/single", "id": "opt-1"},
                quiet=True,
            )
        self.assertTrue(ok)
        self.assertEqual(feedback["type"], "SHOW_CORRECT_ANSWER")
        self.assertEqual(feedback["correct_answer"], {"id": "opt-2"})


class PreviewCandidatesTest(unittest.TestCase):
    def test_single_auto_candidates_follow_option_order(self) -> None:
        task = make_real_task()
        candidates = cdz.build_preview_candidates(
            {str(task["id"]): task}
        )[str(task["id"])]
        self.assertEqual(
            [payload["id"] for payload in candidates],
            ["opt-1", "opt-2"],
        )

    def test_small_multiple_enumerates_nonempty_subsets(self) -> None:
        task = {
            "id": 802670214,
            "answer": {
                "type": "answer/multiple",
                "options": [{"id": "a"}, {"id": "b"}],
            },
        }
        candidates = cdz.auto_preview_candidates(task)
        self.assertEqual(
            [payload["ids"] for payload in candidates],
            [["a"], ["b"], ["a", "b"]],
        )

    def test_candidate_file_loads_string_values_into_payloads(self) -> None:
        task = {
            "id": 802556234,
            "answer": {"type": "answer/string"},
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "candidates.json"
            path.write_text(
                json.dumps({"802556234": ["2", "20"]}),
                encoding="utf-8",
            )
            output = io.StringIO()
            with redirect_stdout(output):
                loaded = cdz.load_preview_candidates_file(
                    path, {"802556234": task}
                )
        self.assertEqual(
            loaded,
            {
                "802556234": [
                    {
                        "@answer_type": "answer/string",
                        "string": ["2"],
                    },
                    {
                        "@answer_type": "answer/string",
                        "string": ["20"],
                    },
                ]
            },
        )
        self.assertIn("Preview-кандидаты загружены", output.getvalue())

    def test_explicit_candidates_are_tried_before_auto(self) -> None:
        task = make_real_task()
        candidates = cdz.build_preview_candidates(
            {str(task["id"]): task},
            {str(task["id"]): ["opt-2"]},
        )[str(task["id"])]
        self.assertEqual(
            [payload["id"] for payload in candidates],
            ["opt-2", "opt-1"],
        )


class PreviewOracleTest(unittest.TestCase):
    def _preview_attempt(self, task: dict, attempt_id: int) -> dict:
        return {
            "challenge_attempt_id": attempt_id,
            "challenge_test_groups": [
                {
                    "challenge_tasks": [
                        {
                            "id": task["id"],
                            "task_order": 1,
                            "answer": task["answer"],
                            "question_elements": [],
                        }
                    ]
                }
            ],
        }

    def _single_result(
        self,
        task: dict,
        attempt_id: int,
        submitted: dict[int, dict],
    ) -> dict:
        payload = submitted[attempt_id]
        correct = payload.get("id") == "opt-2"
        return {
            "results": [
                {
                    "challenge_tasks": [
                        {
                            "id": task["id"],
                            "answer": {
                                "type": "answer/single",
                                "right_answer": {"id": None},
                            },
                            "user_answer": payload,
                            "answer_feedback": {
                                "type": "JUST_CORRECTNESS",
                                "correctness": (
                                    "CORRECT" if correct else "INCORRECT"
                                ),
                            },
                            "score": 1 if correct else 0,
                            "max_score": 1,
                        }
                    ]
                }
            ]
        }

    def test_confirms_candidate_after_wrong_round(self) -> None:
        task = make_real_task()
        task_id = str(task["id"])
        sent: dict[int, dict] = {}
        attempt_no = {"value": 776}

        def start(*_args, **_kwargs):
            attempt_no["value"] += 1
            return self._preview_attempt(task, attempt_no["value"])

        def submit(
            _session,
            _auth,
            _task_id,
            attempt_id,
            payload,
            *,
            quiet=False,
        ):
            sent[attempt_id] = payload
            return True, {"type": "EMPTY"}

        def result(_session, _auth, _preview_id, attempt_id):
            return self._single_result(task, attempt_id, sent)

        output = io.StringIO()
        with (
            mock.patch.object(
                cdz,
                "create_preview_target",
                side_effect=lambda *_a, **_k: ("preview-1", {}),
            ) as target,
            mock.patch.object(
                cdz, "start_preview_attempt", side_effect=start
            ),
            mock.patch.object(
                cdz,
                "submit_answer_with_feedback",
                side_effect=submit,
            ) as submit_mock,
            mock.patch.object(
                cdz, "complete_attempt", return_value={}
            ) as complete,
            mock.patch.object(
                cdz, "fetch_attempt_result", side_effect=result
            ),
            mock.patch.object(cdz, "fetch_task_answers", return_value=None),
            redirect_stdout(output),
        ):
            answers, matched, diagnostics = cdz.run_preview_oracle(
                object(),
                make_auth(),
                "573531",
                {task_id: task},
                preview_mode="default",
                max_rounds=6,
                max_requests=50,
                retry_delay=0,
            )

        self.assertTrue(matched)
        self.assertEqual(
            answers,
            {
                task_id: {
                    "@answer_type": "answer/single",
                    "id": "opt-2",
                }
            },
        )
        self.assertIn("раундов 2", diagnostics)
        self.assertIn("подтверждено 1 из 1", diagnostics)
        self.assertEqual(target.call_count, 2)
        self.assertTrue(
            all(
                call.kwargs["preview_mode"] == "default"
                for call in target.call_args_list
            )
        )
        self.assertEqual(
            [
                call.args[4]["id"]
                for call in submit_mock.call_args_list
            ],
            ["opt-1", "opt-2"],
        )
        self.assertEqual(complete.call_count, 2)

    def test_immediate_correct_answer_feedback_is_confirmed(self) -> None:
        task = make_real_task()
        task_id = str(task["id"])
        output = io.StringIO()
        with (
            mock.patch.object(
                cdz,
                "create_preview_target",
                return_value=("preview-1", {}),
            ) as target,
            mock.patch.object(
                cdz,
                "start_preview_attempt",
                return_value=self._preview_attempt(task, 777),
            ),
            mock.patch.object(
                cdz,
                "submit_answer_with_feedback",
                return_value=(
                    True,
                    {
                        "type": "SHOW_CORRECT_ANSWER",
                        "correctness": "INCORRECT",
                        "correct_answer": {"id": "opt-2"},
                    },
                ),
            ) as submit,
            mock.patch.object(
                cdz, "complete_attempt", return_value={}
            ),
            mock.patch.object(
                cdz, "fetch_attempt_result", return_value=make_result()
            ),
            mock.patch.object(cdz, "fetch_task_answers", return_value=None),
            redirect_stdout(output),
        ):
            answers, matched, diagnostics = cdz.run_preview_oracle(
                object(),
                make_auth(),
                "573531",
                {task_id: task},
                max_rounds=3,
                max_requests=30,
                retry_delay=0,
            )

        self.assertTrue(matched)
        self.assertEqual(
            answers,
            {
                task_id: {
                    "@answer_type": "answer/single",
                    "id": "opt-2",
                }
            },
        )
        self.assertEqual(target.call_count, 1)
        self.assertEqual(submit.call_count, 1)
        self.assertIn("раундов 1", diagnostics)

    def test_exhausted_candidates_are_reported(self) -> None:
        task = make_real_task()
        task_id = str(task["id"])
        sent: dict[int, dict] = {}
        attempt_no = {"value": 776}

        def start(*_args, **_kwargs):
            attempt_no["value"] += 1
            return self._preview_attempt(task, attempt_no["value"])

        def submit(
            _session,
            _auth,
            _task_id,
            attempt_id,
            payload,
            *,
            quiet=False,
        ):
            sent[attempt_id] = payload
            return True, {"type": "EMPTY"}

        def result(_session, _auth, _preview_id, attempt_id):
            return {
                "results": [
                    {
                        "challenge_tasks": [
                            {
                                "id": task["id"],
                                "answer": {
                                    "type": "answer/single",
                                    "right_answer": {"id": None},
                                },
                                "user_answer": sent[attempt_id],
                                "answer_feedback": {
                                    "type": "JUST_CORRECTNESS",
                                    "correctness": "INCORRECT",
                                },
                                "score": 0,
                                "max_score": 1,
                            }
                        ]
                    }
                ]
            }

        output = io.StringIO()
        with (
            mock.patch.object(
                cdz,
                "create_preview_target",
                return_value=("preview-1", {}),
            ) as target,
            mock.patch.object(
                cdz, "start_preview_attempt", side_effect=start
            ),
            mock.patch.object(
                cdz,
                "submit_answer_with_feedback",
                side_effect=submit,
            ) as submit_mock,
            mock.patch.object(
                cdz, "complete_attempt", return_value={}
            ),
            mock.patch.object(
                cdz, "fetch_attempt_result", side_effect=result
            ),
            mock.patch.object(cdz, "fetch_task_answers", return_value=None),
            redirect_stdout(output),
        ):
            answers, matched, diagnostics = cdz.run_preview_oracle(
                object(),
                make_auth(),
                "573531",
                {task_id: task},
                max_rounds=6,
                max_requests=50,
                retry_delay=0,
            )

        self.assertTrue(matched)
        self.assertEqual(answers, {})
        self.assertEqual(target.call_count, 2)
        self.assertEqual(submit_mock.call_count, 2)
        self.assertIn("кандидаты закончились: 802670213", diagnostics)
        self.assertIn("отклонено кандидатов 2", diagnostics)

    def test_round_cap_stops_testing_remaining_candidates(self) -> None:
        task = make_real_task()
        task["answer"]["options"] = [
            {"id": "opt-1"},
            {"id": "opt-2"},
            {"id": "opt-3"},
            {"id": "opt-4"},
        ]
        task_id = str(task["id"])
        sent: dict[int, dict] = {}
        attempt_no = {"value": 776}

        def start(*_args, **_kwargs):
            attempt_no["value"] += 1
            return self._preview_attempt(task, attempt_no["value"])

        def submit(
            _session,
            _auth,
            _task_id,
            attempt_id,
            payload,
            *,
            quiet=False,
        ):
            sent[attempt_id] = payload
            return True, {"type": "EMPTY"}

        def result(_session, _auth, _preview_id, attempt_id):
            payload = sent[attempt_id]
            return {
                "results": [
                    {
                        "challenge_tasks": [
                            {
                                "id": task["id"],
                                "user_answer": payload,
                                "answer_feedback": {
                                    "type": "JUST_CORRECTNESS",
                                    "correctness": "INCORRECT",
                                },
                            }
                        ]
                    }
                ]
            }

        output = io.StringIO()
        with (
            mock.patch.object(
                cdz,
                "create_preview_target",
                return_value=("preview-1", {}),
            ) as target,
            mock.patch.object(
                cdz, "start_preview_attempt", side_effect=start
            ),
            mock.patch.object(
                cdz,
                "submit_answer_with_feedback",
                side_effect=submit,
            ) as submit_mock,
            mock.patch.object(
                cdz, "complete_attempt", return_value={}
            ),
            mock.patch.object(
                cdz, "fetch_attempt_result", side_effect=result
            ),
            mock.patch.object(cdz, "fetch_task_answers", return_value=None),
            redirect_stdout(output),
        ):
            answers, matched, diagnostics = cdz.run_preview_oracle(
                object(),
                make_auth(),
                "573531",
                {task_id: task},
                max_rounds=2,
                max_requests=50,
                retry_delay=0,
            )

        self.assertTrue(matched)
        self.assertEqual(answers, {})
        self.assertEqual(target.call_count, 2)
        self.assertEqual(submit_mock.call_count, 2)
        self.assertIn("лимит раундов preview-oracle", diagnostics)
        self.assertNotIn("кандидаты закончились", diagnostics)
        self.assertIn("отклонено кандидатов 2", diagnostics)

    def test_request_cap_limits_submissions_and_returns_no_guess(self) -> None:
        task = make_real_task()
        task_id = str(task["id"])
        sent: dict[int, dict] = {}
        attempt_no = {"value": 776}

        def start(*_args, **_kwargs):
            attempt_no["value"] += 1
            return self._preview_attempt(task, attempt_no["value"])

        def submit(
            _session,
            _auth,
            _task_id,
            attempt_id,
            payload,
            *,
            quiet=False,
        ):
            sent[attempt_id] = payload
            return True, {"type": "EMPTY"}

        def result(_session, _auth, _preview_id, attempt_id):
            return self._single_result(task, attempt_id, sent)

        output = io.StringIO()
        with (
            mock.patch.object(
                cdz,
                "create_preview_target",
                return_value=("preview-1", {}),
            ) as target,
            mock.patch.object(
                cdz, "start_preview_attempt", side_effect=start
            ),
            mock.patch.object(
                cdz,
                "submit_answer_with_feedback",
                side_effect=submit,
            ) as submit_mock,
            mock.patch.object(
                cdz, "complete_attempt", return_value={}
            ),
            mock.patch.object(
                cdz, "fetch_attempt_result", side_effect=result
            ),
            mock.patch.object(cdz, "fetch_task_answers", return_value=None),
            redirect_stdout(output),
        ):
            answers, matched, diagnostics = cdz.run_preview_oracle(
                object(),
                make_auth(),
                "573531",
                {task_id: task},
                max_rounds=6,
                max_requests=5,
                retry_delay=0,
            )

        self.assertTrue(matched)
        self.assertEqual(answers, {})
        self.assertEqual(target.call_count, 1)
        self.assertEqual(submit_mock.call_count, 1)
        self.assertIn("запросов 5", diagnostics)
        self.assertIn("лимит запросов preview-oracle", diagnostics)

    def test_unsupported_type_without_candidates_is_not_guessed(self) -> None:
        task = {
            "id": 99,
            "answer": {
                "type": "answer/order",
                "options": [{"id": "a"}, {"id": "b"}],
            },
        }
        with (
            mock.patch.object(cdz, "create_preview_target") as target,
            mock.patch.object(
                cdz, "submit_answer_with_feedback"
            ) as submit,
        ):
            answers, matched, diagnostics = cdz.run_preview_oracle(
                object(), make_auth(), "573531", {"99": task}
            )

        self.assertFalse(matched)
        self.assertEqual(answers, {})
        self.assertIn("99 (answer/order)", diagnostics)
        target.assert_not_called()
        submit.assert_not_called()

    def test_no_verdict_result_is_not_treated_as_answer(self) -> None:
        task = make_real_task()
        task_id = str(task["id"])
        output = io.StringIO()
        with (
            mock.patch.object(
                cdz,
                "create_preview_target",
                return_value=("preview-1", {}),
            ) as target,
            mock.patch.object(
                cdz,
                "start_preview_attempt",
                return_value=self._preview_attempt(task, 777),
            ),
            mock.patch.object(
                cdz,
                "submit_answer_with_feedback",
                return_value=(True, {"type": "EMPTY"}),
            ) as submit,
            mock.patch.object(
                cdz, "complete_attempt", return_value={}
            ),
            mock.patch.object(
                cdz, "fetch_attempt_result", return_value=make_result()
            ),
            mock.patch.object(cdz, "fetch_task_answers", return_value=None),
            redirect_stdout(output),
        ):
            answers, matched, diagnostics = cdz.run_preview_oracle(
                object(),
                make_auth(),
                "573531",
                {task_id: task},
                max_rounds=4,
                max_requests=40,
                retry_delay=0,
            )

        self.assertTrue(matched)
        self.assertEqual(answers, {})
        self.assertEqual(target.call_count, 1)
        self.assertEqual(submit.call_count, 1)
        self.assertIn("подтверждено 0 из 1", diagnostics)
        self.assertIn("сервер не дал вердикта", diagnostics)


class FetchPlatformAnswersTest(unittest.TestCase):
    def test_reports_hidden_answers_instead_of_spec_not_found(self) -> None:
        task = make_real_task()
        tasks = [({"id": 1}, task)]
        preview_attempt = {
            "challenge_attempt_id": 777,
            "challenge_test_groups": [
                {
                    "challenge_tasks": [
                        {
                            "id": task["id"],
                            "task_order": 1,
                            "answer": task["answer"],
                            "question_elements": [],
                        }
                    ]
                }
            ],
        }
        diagnostics = (
            "заданий 1; фидбек: JUST_CORRECTNESS×1; "
            "correct_answer: 0; right_answer: 0"
        )
        output = io.StringIO()
        with (
            mock.patch.object(
                cdz,
                "find_test_specifications",
                return_value=[{"id": "494976", "name": "Тест"}],
            ),
            mock.patch.object(
                cdz,
                "create_preview_target",
                return_value=("157397635", {}),
            ),
            mock.patch.object(
                cdz,
                "start_preview_attempt",
                return_value=preview_attempt,
            ),
            mock.patch.object(cdz, "complete_attempt", return_value={}),
            mock.patch.object(
                cdz,
                "fetch_preview_answers_with_retry",
                return_value=({}, None, diagnostics),
            ),
            redirect_stdout(output),
        ):
            answers = cdz.fetch_platform_answers(
                object(),
                make_auth(),
                "157397259",
                tasks,
                title="Тест",
                subject_ids=[1],
            )

        text = output.getvalue()
        self.assertEqual(answers, {})
        self.assertIn("совпала по набору заданий", text)
        self.assertIn("JUST_CORRECTNESS×1", text)
        self.assertNotIn(
            "Подходящая спецификация с теми же заданиями не найдена", text
        )

    def test_reports_not_found_when_task_sets_differ(self) -> None:
        task = make_real_task()
        tasks = [({"id": 1}, task)]
        preview_attempt = {
            "challenge_attempt_id": 777,
            "challenge_test_groups": [
                {
                    "challenge_tasks": [
                        {
                            "id": 999,
                            "task_order": 1,
                            "question_elements": [],
                        }
                    ]
                }
            ],
        }
        output = io.StringIO()
        with (
            mock.patch.object(
                cdz,
                "find_test_specifications",
                return_value=[{"id": "494976", "name": "Тест"}],
            ),
            mock.patch.object(
                cdz,
                "create_preview_target",
                return_value=("157397635", {}),
            ),
            mock.patch.object(
                cdz,
                "start_preview_attempt",
                return_value=preview_attempt,
            ),
            mock.patch.object(cdz, "complete_attempt", return_value={}),
            redirect_stdout(output),
        ):
            answers = cdz.fetch_platform_answers(
                object(),
                make_auth(),
                "157397259",
                tasks,
                title="Тест",
                subject_ids=[1],
            )

        text = output.getvalue()
        self.assertEqual(answers, {})
        self.assertIn(
            "Подходящая спецификация с теми же заданиями не найдена", text
        )

    def test_oracle_returns_confirmed_answers_with_requested_mode(
        self,
    ) -> None:
        task = make_real_task()
        task_id = str(task["id"])
        tasks = [({"id": 1}, task)]
        confirmed = {
            task_id: {
                "@answer_type": "answer/single",
                "id": "opt-2",
            }
        }
        output = io.StringIO()
        with (
            mock.patch.object(
                cdz,
                "find_test_specifications",
                return_value=[{"id": "494976", "name": "Тест"}],
            ),
            mock.patch.object(
                cdz,
                "run_preview_oracle",
                return_value=(
                    confirmed,
                    True,
                    "раундов 2; запросов 9; подтверждено 1 из 1",
                ),
            ) as oracle,
            mock.patch.object(cdz, "create_preview_target") as target,
            redirect_stdout(output),
        ):
            answers = cdz.fetch_platform_answers(
                object(),
                make_auth(),
                "157397259",
                tasks,
                title="Тест",
                subject_ids=[1],
                preview_mode="default",
                preview_oracle=True,
            )

        self.assertEqual(answers, confirmed)
        target.assert_not_called()
        kwargs = oracle.call_args.kwargs
        self.assertEqual(kwargs["preview_mode"], "default")
        self.assertIn(task_id, kwargs["candidates_by_task"])
        self.assertIn("Preview-oracle", output.getvalue())


class PreviewCliValidationTest(unittest.TestCase):
    def test_parser_accepts_preview_oracle_flags(self) -> None:
        args = cdz.build_parser().parse_args(
            [
                "auto",
                "--preview-oracle",
                "--preview-mode",
                "default",
                "--preview-rounds",
                "3",
                "--preview-max-requests",
                "20",
                "--preview-candidates",
                "candidates.json",
            ]
        )
        self.assertTrue(args.preview_oracle)
        self.assertEqual(args.preview_mode, "default")
        self.assertEqual(args.preview_oracle_rounds, 3)
        self.assertEqual(args.preview_oracle_max_requests, 20)
        self.assertEqual(args.preview_candidates, "candidates.json")

    def test_run_auto_rejects_dry_run_with_oracle(self) -> None:
        with self.assertRaises(cdz.CdzError):
            cdz.run_auto(
                object(),
                make_auth(),
                challenge_id="1",
                attempt=None,
                item=None,
                player=None,
                save_path=None,
                dry_run=True,
                preview_oracle=True,
            )

    def test_run_auto_rejects_no_platform_with_oracle(self) -> None:
        with self.assertRaises(cdz.CdzError):
            cdz.run_auto(
                object(),
                make_auth(),
                challenge_id="1",
                attempt=None,
                item=None,
                player=None,
                save_path=None,
                platform=False,
                preview_oracle=True,
            )


if __name__ == "__main__":
    unittest.main()
