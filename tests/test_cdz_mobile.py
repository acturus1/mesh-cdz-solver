"""Мок-тесты Android-моста ``cdz_mobile`` без реальной сети.

Все данные пишутся во временный CDZ_DATA_ROOT, пользовательские
``.env``/``answers/``/``attempts/`` не затрагиваются.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import cdz_mobile  # noqa: E402


class MobileBridgeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        for key in ("MESH_TOKEN", "MESH_REFRESH_TOKEN", "CDZ_DATA_ROOT"):
            os.environ.pop(key, None)
        sys.modules.pop("cdz", None)
        cdz_mobile._cdz_module = None
        cdz_mobile._configured_root = None
        cdz_mobile._logging_configured = False
        result = self._call(cdz_mobile.configure(str(self.root)))
        self.assertTrue(result["ok"], result)
        self.cdz = cdz_mobile._cdz_module
        self.item = self.cdz.CdzItem(
            index=1,
            event_date="2026-12-16",
            subject="Математика",
            title="Домашний тест",
            homework_entry_id=123,
            material_uuid="material-1",
            description="",
        )
        self.attempt = {
            "challenge_attempt_id": 555,
            "challenge_test_groups": [
                {
                    "challenge_tasks": [
                        {
                            "id": 42,
                            "task_order": 1,
                            "answer": {
                                "type": "answer/string",
                                "options": [],
                            },
                            "question_elements": [],
                        }
                    ]
                }
            ],
        }

    def tearDown(self) -> None:
        for key in ("MESH_TOKEN", "MESH_REFRESH_TOKEN", "CDZ_DATA_ROOT"):
            os.environ.pop(key, None)
        sys.modules.pop("cdz", None)
        cdz_mobile._cdz_module = None
        cdz_mobile._configured_root = None
        cdz_mobile._logging_configured = False
        root_logger = logging.getLogger()
        for handler in list(root_logger.handlers):
            handler.close()
            root_logger.removeHandler(handler)
        self.temp_dir.cleanup()

    @staticmethod
    def _call(raw: str) -> dict:
        result = json.loads(raw)
        if not result.get("ok", False):
            raise AssertionError(f"Bridge error: {result}")
        return result

    @staticmethod
    def _args(**kwargs) -> mock.Mock:
        return mock.Mock(**kwargs)

    def _save_attempt(self) -> Path:
        return self.cdz.save_attempt(self.item, "challenge-1", self.attempt)

    def test_configure_and_tokens_use_private_root(self) -> None:
        self.assertTrue((self.root / "logs").is_dir() or self.root.is_dir())

        status = self._call(cdz_mobile.get_token_status())
        self.assertFalse(status["has_token"])
        self.assertEqual(status["status"], "missing")

        saved = self._call(
            cdz_mobile.save_token("Bearer secret-token", "refresh-token")
        )
        self.assertTrue(saved["changed"])
        self.assertTrue(saved["has_token"])

        tokens = self._call(cdz_mobile.get_tokens())
        self.assertEqual(tokens["token"], "secret-token")
        self.assertEqual(tokens["refresh_token"], "refresh-token")

        env_text = (self.root / ".env").read_text(encoding="utf-8")
        self.assertIn("MESH_TOKEN=secret-token", env_text)
        self.assertIn("MESH_REFRESH_TOKEN=refresh-token", env_text)

    def test_resolve_task_numbers_with_exclusions(self) -> None:
        self.assertEqual(
            cdz_mobile._resolve_task_numbers(self.cdz, "1-5,8", "2,4-5", 10),
            {1, 3, 8},
        )
        self.assertIsNone(
            cdz_mobile._resolve_task_numbers(self.cdz, "", "", 10)
        )
        self.assertEqual(
            cdz_mobile._resolve_task_numbers(self.cdz, None, "1,3", 4),
            {2, 4},
        )
        with self.assertRaises(Exception):
            cdz_mobile._resolve_task_numbers(self.cdz, "1-5", "1-5", 10)
        with self.assertRaises(Exception):
            cdz_mobile._resolve_task_numbers(self.cdz, "1", "99", 5)

        raw = cdz_mobile.run_auto_job(
            json.dumps({"mode": "existing", "duration_jitter_minutes": -1})
        )
        result = json.loads(raw)
        self.assertFalse(result["ok"])
        self.assertIn("Погрешность", result["error"])

    def test_list_cdz_maps_items_without_network(self) -> None:
        cfg = self._args(token="token")
        with (
            mock.patch.object(self.cdz, "load_config", return_value=cfg),
            mock.patch.object(self.cdz, "make_session", return_value=object()),
            mock.patch.object(
                self.cdz, "collect_cdz", return_value=[self.item]
            ) as collect,
            mock.patch.object(
                self.cdz, "authenticate_uchebnik", return_value=object()
            ),
            mock.patch.object(
                self.cdz, "collect_cdz_progress", return_value={}
            ),
        ):
            result = self._call(
                cdz_mobile.list_cdz("2026-12-01", "2026-12-31")
            )

        self.assertEqual(result["count"], 1)
        self.assertEqual(result["items"][0]["subject"], "Математика")
        self.assertEqual(result["items"][0]["homework_entry_id"], 123)
        self.assertIsNone(result["items"][0]["progress"])
        self.assertEqual(
            collect.call_args.args[2].isoformat(), "2026-12-01"
        )
        self.assertEqual(
            collect.call_args.args[3].isoformat(), "2026-12-31"
        )

    def test_list_cdz_includes_progress_and_survives_failure(self) -> None:
        cfg = self._args(token="token")
        summary = {
            "status": "completed",
            "status_text": "выполнено",
            "attempts_used": 2,
            "attempts_max": 3,
            "best_got": 9,
            "best_max": 10,
            "last_got": 7,
            "last_max": 10,
            "completed_count": 2,
            "open_count": 0,
        }
        with (
            mock.patch.object(self.cdz, "load_config", return_value=cfg),
            mock.patch.object(self.cdz, "make_session", return_value=object()),
            mock.patch.object(
                self.cdz, "collect_cdz", return_value=[self.item]
            ),
            mock.patch.object(
                self.cdz, "authenticate_uchebnik", return_value=object()
            ),
            mock.patch.object(
                self.cdz,
                "collect_cdz_progress",
                return_value={(123, "material-1"): summary},
            ),
        ):
            result = self._call(
                cdz_mobile.list_cdz("2026-12-01", "2026-12-31")
            )

        progress = result["items"][0]["progress"]
        self.assertEqual(progress["status"], "completed")
        self.assertEqual(progress["status_text"], "выполнено")
        self.assertEqual(progress["best_got"], 9)
        self.assertEqual(progress["best_max"], 10)
        self.assertEqual(progress["attempts_used"], 2)
        self.assertEqual(progress["attempts_max"], 3)

        with (
            mock.patch.object(self.cdz, "load_config", return_value=cfg),
            mock.patch.object(self.cdz, "make_session", return_value=object()),
            mock.patch.object(
                self.cdz, "collect_cdz", return_value=[self.item]
            ),
            mock.patch.object(
                self.cdz,
                "authenticate_uchebnik",
                side_effect=RuntimeError("нет доступа"),
            ),
        ):
            fallback = self._call(
                cdz_mobile.list_cdz("2026-12-01", "2026-12-31")
            )

        self.assertEqual(fallback["count"], 1)
        self.assertIsNone(fallback["items"][0]["progress"])

    def test_list_cdz_rejects_invalid_dates(self) -> None:
        raw = cdz_mobile.list_cdz("2026-12-31", "2026-12-01")
        result = json.loads(raw)
        self.assertFalse(result["ok"])
        self.assertIn("Дата начала", result["error"])

        bad_format = json.loads(cdz_mobile.list_cdz("16.12.2026", "2026-12-31"))
        self.assertFalse(bad_format["ok"])
        self.assertIn("YYYY-MM-DD", bad_format["error"])

    def test_start_manual_attempt_saves_real_file(self) -> None:
        cfg = self._args(token="token")
        with (
            mock.patch.object(self.cdz, "load_config", return_value=cfg),
            mock.patch.object(self.cdz, "make_session", return_value=object()),
            mock.patch.object(
                self.cdz,
                "resolve_player_url",
                return_value={"challenge_id": "challenge-1"},
            ),
            mock.patch.object(
                self.cdz, "authenticate_uchebnik", return_value=object()
            ),
            mock.patch.object(
                self.cdz, "start_attempt", return_value=self.attempt
            ),
        ):
            result = self._call(
                cdz_mobile.start_manual_attempt(
                    json.dumps(self.item.__dict__, ensure_ascii=False)
                )
            )

        save_path = Path(result["save_path"])
        self.assertTrue(save_path.is_file())
        self.assertEqual(save_path.parent, self.root / "attempts")
        self.assertEqual(result["challenge_id"], "challenge-1")
        self.assertEqual(result["attempt_id"], 555)
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["item_key"], "123:material-1")

    def test_auto_new_passes_duration_and_complete_mode(self) -> None:
        cfg = self._args(token="token")
        captured: dict = {}

        def fake_run_auto(*args, **kwargs) -> None:
            captured.update(kwargs)

        payload = {
            "mode": "new",
            "item": self.item.__dict__,
            "complete_mode": "auto",
            "reanswer": False,
            "duration_minutes": 12.5,
            "duration_jitter_minutes": 3.5,
            "task_numbers": "1",
        }
        with (
            mock.patch.object(self.cdz, "load_config", return_value=cfg),
            mock.patch.object(self.cdz, "make_session", return_value=object()),
            mock.patch.object(
                self.cdz,
                "resolve_player_url",
                return_value={"challenge_id": "challenge-1"},
            ),
            mock.patch.object(
                self.cdz, "authenticate_uchebnik", return_value=object()
            ),
            mock.patch.object(
                self.cdz, "start_attempt", return_value=self.attempt
            ),
            mock.patch.object(
                self.cdz, "run_auto", side_effect=fake_run_auto
            ) as run_auto,
        ):
            result = self._call(
                cdz_mobile.run_auto_job(json.dumps(payload))
            )

        self.assertTrue(run_auto.called)
        self.assertEqual(captured["duration_minutes"], 12.5)
        self.assertEqual(captured["duration_jitter_minutes"], 3.5)
        self.assertEqual(captured["task_numbers"], {1})
        self.assertEqual(captured["complete_mode"], "auto")
        self.assertEqual(captured["mode"] if "mode" in captured else "new", "new")
        self.assertTrue(Path(result["save_path"]).is_file())
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["answered"], 0)

    def test_auto_new_returns_partial_attempt_on_failure(self) -> None:
        cfg = self._args(token="token")
        with (
            mock.patch.object(self.cdz, "load_config", return_value=cfg),
            mock.patch.object(self.cdz, "make_session", return_value=object()),
            mock.patch.object(
                self.cdz,
                "resolve_player_url",
                return_value={"challenge_id": "challenge-1"},
            ),
            mock.patch.object(
                self.cdz, "authenticate_uchebnik", return_value=object()
            ),
            mock.patch.object(
                self.cdz, "start_attempt", return_value=self.attempt
            ),
            mock.patch.object(
                self.cdz,
                "run_auto",
                side_effect=RuntimeError("сеть недоступна"),
            ),
        ):
            raw = cdz_mobile.run_auto_job(
                json.dumps(
                    {
                        "mode": "new",
                        "item": self.item.__dict__,
                        "duration_minutes": 5,
                    }
                )
            )

        result = json.loads(raw)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "сеть недоступна")
        self.assertTrue(result["partial"])
        self.assertTrue(Path(result["save_path"]).is_file())

    def test_load_answer_and_complete_flow(self) -> None:
        save_path = self._save_attempt()
        snapshot = self._call(cdz_mobile.load_attempt(str(save_path)))
        self.assertEqual(snapshot["total"], 1)
        self.assertEqual(snapshot["answered_count"], 0)
        self.assertFalse(snapshot["tasks"][0]["answered"])
        self.assertEqual(snapshot["item_key"], "123:material-1")

        cfg = self._args(token="token")
        with (
            mock.patch.object(self.cdz, "load_config", return_value=cfg),
            mock.patch.object(self.cdz, "make_session", return_value=object()),
            mock.patch.object(
                self.cdz, "authenticate_uchebnik", return_value=object()
            ),
            mock.patch.object(
                self.cdz, "submit_answer", return_value=True
            ) as submit,
        ):
            sent = self._call(
                cdz_mobile.send_answer(str(save_path), "42", "привет")
            )

        self.assertEqual(sent["task_number"], 1)
        self.assertEqual(sent["answer_text"], "привет")
        self.assertTrue(submit.called)

        snapshot = self._call(cdz_mobile.load_attempt(str(save_path)))
        self.assertEqual(snapshot["answered_count"], 1)
        self.assertTrue(snapshot["tasks"][0]["answered"])
        self.assertEqual(snapshot["tasks"][0]["answer_text"], "привет")

        with (
            mock.patch.object(self.cdz, "load_config", return_value=cfg),
            mock.patch.object(self.cdz, "make_session", return_value=object()),
            mock.patch.object(
                self.cdz, "authenticate_uchebnik", return_value=object()
            ),
            mock.patch.object(
                self.cdz,
                "complete_attempt",
                return_value=({"ok": True}, "сервер принял завершение"),
            ) as complete,
            mock.patch.object(
                self.cdz, "fetch_attempt_result", return_value={"score": 5}
            ),
            mock.patch.object(
                self.cdz,
                "print_result_summary",
                side_effect=lambda _result: print("Итог: 5 из 5"),
            ),
        ):
            done = self._call(
                cdz_mobile.complete_attempt(str(save_path), "")
            )

        self.assertEqual(done["challenge_id"], "challenge-1")
        self.assertEqual(done["attempt_id"], 555)
        self.assertIn("Итог: 5", done["summary"])
        self.assertEqual(
            complete.call_args.args[2], "challenge-1"
        )

    def test_send_answer_rejects_unknown_task(self) -> None:
        save_path = self._save_attempt()
        result = json.loads(
            cdz_mobile.send_answer(str(save_path), "999", "ответ")
        )
        self.assertFalse(result["ok"])
        self.assertIn("не найдено", result["error"])


if __name__ == "__main__":
    unittest.main()
