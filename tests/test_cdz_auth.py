"""Тесты проверки токенов и обновления MESH_TOKEN без реальной сети."""

from __future__ import annotations

import base64
import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import cdz  # noqa: E402


def make_jwt(payload: dict) -> str:
    def encode(data: dict) -> str:
        raw = json.dumps(data, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    return f"{encode({'alg': 'none', 'typ': 'JWT'})}.{encode(payload)}.sig"


def make_token(seconds_left: int, *, person: str = "person-1") -> str:
    return make_jwt(
        {
            "exp": int(time.time()) + seconds_left,
            "msh": person,
            "prf": [{"type": "student", "id": "profile-1"}],
        }
    )


def make_response(
    status: int,
    text: str = "",
    *,
    headers: dict[str, str] | None = None,
    cookies: dict[str, str] | None = None,
) -> mock.Mock:
    response = mock.Mock()
    response.status_code = status
    response.ok = 200 <= status < 300
    response.text = text
    response.headers = headers or {}
    response.cookies = cookies or {}
    return response


class ValidateAuthTokenTest(unittest.TestCase):
    def test_valid_token_passes_and_is_stripped(self) -> None:
        self.assertEqual(
            cdz.validate_auth_token("  abc_DEF-123.xy=  ", "MESH_TOKEN"),
            "abc_DEF-123.xy=",
        )

    def test_ellipsis_is_rejected_with_clear_hint(self) -> None:
        with self.assertRaises(cdz.CdzError) as ctx:
            cdz.validate_auth_token("abc…def", "MESH_TOKEN")
        message = str(ctx.exception)
        self.assertIn("MESH_TOKEN", message)
        self.assertIn("U+2026", message)
        self.assertIn("скопирован не полностью", message)
        self.assertIn(cdz.MESH_REFRESH_LINK, message)
        self.assertNotIn("DevTools", message)
        self.assertNotIn("cookie", message.lower())

    def test_forbidden_separators_are_rejected(self) -> None:
        for bad in ("abc def", "abc;def", "abc|def", "abc#def", 'abc"def'):
            with self.subTest(bad=bad):
                with self.assertRaises(cdz.CdzError):
                    cdz.validate_auth_token(bad, "MESH_TOKEN")

    def test_empty_token_is_rejected(self) -> None:
        with self.assertRaises(cdz.CdzError):
            cdz.validate_auth_token("   ", "MESH_TOKEN")


class ExtractRefreshedTokenTest(unittest.TestCase):
    def test_extracts_bare_and_quoted_jwt(self) -> None:
        token = make_token(3600)
        self.assertEqual(cdz.extract_refreshed_token(f"  {token}\n"), token)
        self.assertEqual(
            cdz.extract_refreshed_token(json.dumps(token)), token
        )

    def test_extracts_json_envelope_keys(self) -> None:
        token = make_token(3600)
        for key in ("token", "aupd_token", "accessToken", "access_token"):
            with self.subTest(key=key):
                raw = json.dumps({key: token})
                self.assertEqual(cdz.extract_refreshed_token(raw), token)

    def test_extracts_token_embedded_in_json_html_and_text(self) -> None:
        token = make_token(3600)
        samples = (
            json.dumps({"result": {"data": {"token": token}}}),
            f'<html><script>window.__TOKEN__ = "{token}";</script></html>',
            f"prefix {token} suffix",
            f'{{"token": "{token}"}}',
        )
        for raw in samples:
            with self.subTest(raw=raw[:40]):
                self.assertEqual(cdz.extract_refreshed_token(raw), token)

    def test_rejects_non_jwt_bodies(self) -> None:
        for raw in (
            "",
            "<html>login</html>",
            "not-a-jwt",
            "{}",
            "[]",
            "a.b.c",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(cdz.extract_refreshed_token(raw), "")


class RefreshMeshTokenTest(unittest.TestCase):
    def test_bare_jwt_refresh_uses_bearer_without_refresh_token(self) -> None:
        old_token = make_token(60)
        new_token = make_token(3600)
        response = make_response(200, new_token)
        session = mock.MagicMock()
        session.get.return_value = response

        with mock.patch.object(
            cdz.requests, "Session", return_value=session
        ):
            refreshed = cdz.refresh_mesh_token(
                old_token, profile_id="profile-1"
            )

        self.assertEqual(refreshed, new_token)
        session.get.assert_called_once()
        args, kwargs = session.get.call_args
        self.assertEqual(args[0], cdz.MESH_TOKEN_REFRESH_URL)
        self.assertEqual(
            kwargs["params"], {"roleId": "1", "subsystem": "2"}
        )
        self.assertEqual(kwargs["timeout"], 30)
        self.assertFalse(kwargs["allow_redirects"])
        headers = kwargs["headers"]
        self.assertEqual(headers["Authorization"], f"Bearer {old_token}")
        self.assertEqual(headers["Auth-Token"], old_token)
        self.assertEqual(headers["X-Mes-Subsystem"], "familyweb")
        self.assertEqual(headers["X-Mes-RoleId"], "1")
        self.assertEqual(headers["Profile-Id"], "profile-1")
        self.assertNotIn("Cookie", headers)

    def test_http_201_and_json_envelope_are_accepted(self) -> None:
        new_token = make_token(3600)
        for status, key in (
            (201, "token"),
            (200, "aupd_token"),
            (200, "accessToken"),
            (200, "access_token"),
        ):
            with self.subTest(status=status, key=key):
                response = make_response(
                    status, json.dumps({key: new_token})
                )
                session = mock.MagicMock()
                session.get.return_value = response
                with mock.patch.object(
                    cdz.requests, "Session", return_value=session
                ):
                    refreshed = cdz.refresh_mesh_token(make_token(60))
                self.assertEqual(refreshed, new_token)

    def test_falls_back_to_familyweb_subsystem(self) -> None:
        new_token = make_token(3600)
        session = mock.MagicMock()
        session.get.side_effect = [
            make_response(401),
            make_response(200, new_token),
        ]
        with mock.patch.object(
            cdz.requests, "Session", return_value=session
        ):
            refreshed = cdz.refresh_mesh_token(make_token(60))

        self.assertEqual(refreshed, new_token)
        self.assertEqual(session.get.call_count, 2)
        first = session.get.call_args_list[0].kwargs
        second = session.get.call_args_list[1].kwargs
        self.assertEqual(first["params"]["subsystem"], "2")
        self.assertEqual(second["params"]["subsystem"], "familyweb")

    def test_http_error_raises_cdz_error_with_login_link(self) -> None:
        session = mock.MagicMock()
        session.get.return_value = make_response(401, "Unauthorized")
        with mock.patch.object(
            cdz.requests, "Session", return_value=session
        ):
            with self.assertRaises(cdz.CdzError) as ctx:
                cdz.refresh_mesh_token(make_token(60))

        message = str(ctx.exception)
        self.assertIn("HTTP 401", message)
        self.assertIn(cdz.MESH_REFRESH_LINK, message)

    def test_invalid_body_raises_cdz_error(self) -> None:
        session = mock.MagicMock()
        session.get.return_value = make_response(200, "<html>login</html>")
        with mock.patch.object(
            cdz.requests, "Session", return_value=session
        ):
            with self.assertRaises(cdz.CdzError) as ctx:
                cdz.refresh_mesh_token(make_token(60))

        self.assertIn("некорректный", str(ctx.exception))

    def test_extracts_token_from_html_body(self) -> None:
        new_token = make_token(3600)
        response = make_response(
            200,
            f"<html><body><pre>{new_token}</pre></body></html>",
        )
        session = mock.MagicMock()
        session.get.return_value = response
        with mock.patch.object(
            cdz.requests, "Session", return_value=session
        ):
            refreshed = cdz.refresh_mesh_token(make_token(60))
        self.assertEqual(refreshed, new_token)

    def test_extracts_token_from_redirect_location(self) -> None:
        new_token = make_token(3600)
        response = make_response(
            302,
            "",
            headers={
                "Location": f"https://school.mos.ru/?token={new_token}"
            },
        )
        session = mock.MagicMock()
        session.get.return_value = response
        with mock.patch.object(
            cdz.requests, "Session", return_value=session
        ):
            refreshed = cdz.refresh_mesh_token(make_token(60))
        self.assertEqual(refreshed, new_token)

    def test_extracts_token_from_set_cookie(self) -> None:
        new_token = make_token(3600)
        response = make_response(
            302,
            "",
            headers={
                "Set-Cookie": (
                    f"aupd_token={new_token}; Path=/; Domain=.mos.ru; "
                    "HttpOnly"
                )
            },
        )
        session = mock.MagicMock()
        session.get.return_value = response
        with mock.patch.object(
            cdz.requests, "Session", return_value=session
        ):
            refreshed = cdz.refresh_mesh_token(make_token(60))
        self.assertEqual(refreshed, new_token)

    def test_continues_after_network_error(self) -> None:
        new_token = make_token(3600)
        session = mock.MagicMock()
        session.get.side_effect = [
            cdz.requests.ConnectionError("boom"),
            make_response(200, new_token),
        ]
        with mock.patch.object(
            cdz.requests, "Session", return_value=session
        ):
            refreshed = cdz.refresh_mesh_token(make_token(60))
        self.assertEqual(refreshed, new_token)
        self.assertEqual(session.get.call_count, 2)

    def test_network_error_is_wrapped_as_cdz_error(self) -> None:
        session = mock.MagicMock()
        session.get.side_effect = cdz.requests.ConnectionError("boom")
        with mock.patch.object(
            cdz.requests, "Session", return_value=session
        ):
            with self.assertRaises(cdz.CdzError) as ctx:
                cdz.refresh_mesh_token(make_token(60))

        message = str(ctx.exception)
        self.assertIn("Не удалось обновить токен", message)
        self.assertIn("boom", message)
        self.assertIn(cdz.MESH_REFRESH_LINK, message)

    def test_malformed_current_token_does_not_call_network(self) -> None:
        with mock.patch.object(cdz.requests, "Session") as session_cls:
            with self.assertRaises(cdz.CdzError) as ctx:
                cdz.refresh_mesh_token("bad token")
        session_cls.assert_not_called()
        self.assertIn("MESH_TOKEN", str(ctx.exception))


class LoadConfigTokenTest(unittest.TestCase):
    def test_malformed_mesh_token_rejected_before_requests(self) -> None:
        env = {"MESH_TOKEN": "bad token", "MESH_REFRESH_TOKEN": "bad…refresh"}
        with mock.patch.object(
            cdz,
            "get_env",
            side_effect=lambda name, default=None: env.get(name, default),
        ), mock.patch.object(cdz.requests, "Session") as session_cls:
            with self.assertRaises(cdz.CdzError) as ctx:
                cdz._load_config()
        session_cls.assert_not_called()
        self.assertIn("MESH_TOKEN", str(ctx.exception))

    def test_fresh_token_skips_refresh_and_ignores_malformed_legacy_env(
        self,
    ) -> None:
        token = make_token(3600)
        env = {"MESH_TOKEN": token, "MESH_REFRESH_TOKEN": "bad…refresh"}
        with mock.patch.object(
            cdz,
            "get_env",
            side_effect=lambda name, default=None: env.get(name, default),
        ), mock.patch.object(cdz.requests, "Session") as session_cls:
            cfg = cdz._load_config()
        session_cls.assert_not_called()
        self.assertEqual(cfg.token, token)
        self.assertEqual(cfg.profile_id, "profile-1")
        self.assertEqual(cfg.person_id, "person-1")

    def test_expiring_token_refreshes_without_refresh_token_and_saves_env(
        self,
    ) -> None:
        old_token = make_token(15)
        new_token = make_token(3600)
        env = {"MESH_TOKEN": old_token, "MESH_REFRESH_TOKEN": "bad…refresh"}
        session = mock.MagicMock()
        session.get.return_value = make_response(200, new_token)

        with mock.patch.object(
            cdz,
            "get_env",
            side_effect=lambda name, default=None: env.get(name, default),
        ), mock.patch.object(
            cdz.requests, "Session", return_value=session
        ), mock.patch.object(cdz, "update_env_file") as update_env, \
                mock.patch.dict(os.environ, {}, clear=True), \
                redirect_stdout(io.StringIO()) as output:
            cfg = cdz._load_config()
            env_token = os.environ.get("MESH_TOKEN")
            env_has_refresh = "MESH_REFRESH_TOKEN" in os.environ

        self.assertEqual(cfg.token, new_token)
        update_env.assert_called_once_with({"MESH_TOKEN": new_token})
        self.assertEqual(env_token, new_token)
        self.assertFalse(env_has_refresh)
        self.assertIn("автоматически обновлён", output.getvalue())
        headers = session.get.call_args.kwargs["headers"]
        self.assertEqual(headers["Authorization"], f"Bearer {old_token}")

    def test_refresh_failure_near_expiry_raises_with_login_link(self) -> None:
        old_token = make_token(15)
        env = {"MESH_TOKEN": old_token}
        session = mock.MagicMock()
        session.get.return_value = make_response(401, "Unauthorized")

        with mock.patch.object(
            cdz,
            "get_env",
            side_effect=lambda name, default=None: env.get(name, default),
        ), mock.patch.object(
            cdz.requests, "Session", return_value=session
        ), mock.patch.object(cdz, "update_env_file") as update_env, \
                redirect_stdout(io.StringIO()):
            with self.assertRaises(cdz.CdzError) as ctx:
                cdz._load_config()

        update_env.assert_not_called()
        message = str(ctx.exception)
        self.assertIn("HTTP 401", message)
        self.assertIn(cdz.MESH_REFRESH_LINK, message)

    def test_refresh_failure_with_margin_warns_and_keeps_old_token(
        self,
    ) -> None:
        old_token = make_token(120)
        env = {"MESH_TOKEN": old_token}
        session = mock.MagicMock()
        session.get.return_value = make_response(503, "Unavailable")

        with mock.patch.object(
            cdz,
            "get_env",
            side_effect=lambda name, default=None: env.get(name, default),
        ), mock.patch.object(
            cdz.requests, "Session", return_value=session
        ), mock.patch.object(cdz, "update_env_file") as update_env, \
                redirect_stdout(io.StringIO()) as output:
            cfg = cdz._load_config()

        update_env.assert_not_called()
        self.assertEqual(cfg.token, old_token)
        self.assertIn("⚠", output.getvalue())

    def test_allow_refresh_false_skips_network(self) -> None:
        token = make_token(120)
        env = {"MESH_TOKEN": token}
        with mock.patch.object(
            cdz,
            "get_env",
            side_effect=lambda name, default=None: env.get(name, default),
        ), mock.patch.object(cdz.requests, "Session") as session_cls:
            cfg = cdz._load_config(allow_refresh=False)
        session_cls.assert_not_called()
        self.assertEqual(cfg.token, token)


class UpdateEnvFileTest(unittest.TestCase):
    def test_updates_only_mesh_token_and_preserves_other_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(
                "MESH_TOKEN=old-token\n"
                "OTHER=1\n"
                "MESH_REFRESH_TOKEN=bad…refresh\n",
                encoding="utf-8",
            )
            with mock.patch.object(cdz, "ENV_PATH", env_path):
                cdz.update_env_file({"MESH_TOKEN": "new-token"})

            content = env_path.read_text(encoding="utf-8")
        self.assertIn("MESH_TOKEN=new-token\n", content)
        self.assertIn("OTHER=1\n", content)
        self.assertIn("MESH_REFRESH_TOKEN=bad…refresh\n", content)
        self.assertNotIn("old-token", content)


if __name__ == "__main__":
    unittest.main()
