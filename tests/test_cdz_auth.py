"""Тесты проверки токенов и обновления MESH_TOKEN без реальной сети."""

from __future__ import annotations

import base64
import json
import sys
import time
import unittest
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


class ValidateAuthTokenTest(unittest.TestCase):
    def test_valid_tokens_pass_and_are_stripped(self) -> None:
        self.assertEqual(
            cdz.validate_auth_token("  abc_DEF-123.xy=  ", "MESH_TOKEN"),
            "abc_DEF-123.xy=",
        )
        self.assertEqual(
            cdz.validate_auth_token("refresh+token/value~1", "MESH_REFRESH_TOKEN"),
            "refresh+token/value~1",
        )

    def test_ellipsis_is_rejected_with_clear_hint(self) -> None:
        with self.assertRaises(cdz.CdzError) as ctx:
            cdz.validate_auth_token("abc…def", "MESH_REFRESH_TOKEN")
        message = str(ctx.exception)
        self.assertIn("MESH_REFRESH_TOKEN", message)
        self.assertIn("U+2026", message)
        self.assertIn("скопировано не полностью", message)
        self.assertIn("aupd_refresh_token", message)

    def test_forbidden_cookie_separators_are_rejected(self) -> None:
        for bad in ("abc def", "abc;def", "abc|def", "abc#def", 'abc"def'):
            with self.subTest(bad=bad):
                with self.assertRaises(cdz.CdzError):
                    cdz.validate_auth_token(bad, "MESH_REFRESH_TOKEN")

    def test_empty_token_is_rejected(self) -> None:
        with self.assertRaises(cdz.CdzError):
            cdz.validate_auth_token("   ", "MESH_TOKEN")


class RefreshMeshTokensTest(unittest.TestCase):
    def test_malformed_refresh_token_does_not_call_network(self) -> None:
        with mock.patch.object(cdz.requests, "Session") as session_cls:
            with self.assertRaises(cdz.CdzError) as ctx:
                cdz.refresh_mesh_tokens("bad…token")
        session_cls.assert_not_called()
        self.assertIn("MESH_REFRESH_TOKEN", str(ctx.exception))

    def test_unicode_encode_error_is_wrapped_as_cdz_error(self) -> None:
        session = mock.MagicMock()
        session.post.side_effect = UnicodeEncodeError(
            "latin-1", "…", 0, 1, "ordinal not in range(256)"
        )
        with mock.patch.object(
            cdz.requests, "Session", return_value=session
        ):
            with self.assertRaises(cdz.CdzError) as ctx:
                cdz.refresh_mesh_tokens("valid_refresh_token")
        self.assertIn("MESH_REFRESH_TOKEN", str(ctx.exception))

    def test_successful_refresh_returns_new_pair(self) -> None:
        access_token = make_jwt(
            {
                "exp": int(time.time()) + 3600,
                "msh": "person-1",
                "prf": [{"type": "student", "id": "profile-1"}],
            }
        )
        response = mock.Mock()
        response.ok = True
        response.status_code = 200
        response.json.return_value = {
            "access_token": access_token,
            "refresh_token": "new_refresh_token",
        }
        session = mock.MagicMock()
        session.post.return_value = response
        with mock.patch.object(
            cdz.requests, "Session", return_value=session
        ):
            new_access, new_refresh = cdz.refresh_mesh_tokens(
                "old_refresh_token"
            )
        self.assertEqual(new_access, access_token)
        self.assertEqual(new_refresh, "new_refresh_token")
        session.post.assert_called_once_with(
            cdz.MESH_REFRESH_URL,
            cookies={"aupd_refresh_token": "old_refresh_token"},
            data={},
            timeout=30,
        )


class LoadConfigTokenTest(unittest.TestCase):
    def test_malformed_mesh_token_rejected_before_requests(self) -> None:
        env = {"MESH_TOKEN": "bad token", "MESH_REFRESH_TOKEN": ""}
        with mock.patch.object(
            cdz,
            "get_env",
            side_effect=lambda name, default=None: env.get(name, default),
        ):
            with self.assertRaises(cdz.CdzError) as ctx:
                cdz._load_config()
        self.assertIn("MESH_TOKEN", str(ctx.exception))

    def test_malformed_refresh_token_near_expiry_gives_clear_error(self) -> None:
        token = make_jwt(
            {
                "exp": int(time.time()) + 15,
                "msh": "person-1",
                "prf": [{"type": "student", "id": "profile-1"}],
            }
        )
        env = {"MESH_TOKEN": token, "MESH_REFRESH_TOKEN": "bad…refresh"}
        with mock.patch.object(
            cdz,
            "get_env",
            side_effect=lambda name, default=None: env.get(name, default),
        ), mock.patch.object(cdz.requests, "Session") as session_cls:
            with self.assertRaises(cdz.CdzError) as ctx:
                cdz._load_config()
        session_cls.assert_not_called()
        message = str(ctx.exception)
        self.assertIn("MESH_REFRESH_TOKEN", message)
        self.assertIn("U+2026", message)


if __name__ == "__main__":
    unittest.main()
