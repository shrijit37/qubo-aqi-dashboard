import base64
import hashlib
import os
import unittest
from unittest.mock import patch

from aqi_auth import (
    auth_enabled,
    basic_token_matches,
    create_session_token,
    credentials_match,
    session_days,
    session_secret,
    verify_session_token,
)

CREDENTIALS = {"AQI_USERNAME": "alice", "AQI_PASSWORD": "correct horse"}


class SessionTokenTests(unittest.TestCase):
    def test_round_trip(self):
        with patch.dict(os.environ, CREDENTIALS, clear=True):
            token, expires_at = create_session_token("alice", now=1_000, ttl=60)
            payload = verify_session_token(token, now=1_030)
        self.assertEqual(payload["sub"], "alice")
        self.assertEqual(expires_at, 1_060)
        self.assertEqual(payload["exp"], 1_060)

    def test_expired_token_is_rejected(self):
        with patch.dict(os.environ, CREDENTIALS, clear=True):
            token, _ = create_session_token("alice", now=1_000, ttl=60)
            payload = verify_session_token(token, now=1_061)
        self.assertIsNone(payload)

    def test_sub_second_expiry_is_rejected(self):
        with patch.dict(os.environ, CREDENTIALS, clear=True):
            token, _ = create_session_token("alice", now=1_000.0, ttl=0.5)
            self.assertIsNotNone(verify_session_token(token, now=1_000.1))
            self.assertIsNone(verify_session_token(token, now=1_000.6))

    def test_tampered_token_is_rejected(self):
        with patch.dict(os.environ, CREDENTIALS, clear=True):
            token, _ = create_session_token("alice", now=1_000, ttl=60)
            encoded, signature = token.split(".")
            tampered = f"{encoded[:-1]}A.{signature}"
            payload = verify_session_token(tampered, now=1_030)
        self.assertIsNone(payload)

    def test_other_secret_is_rejected(self):
        token, _ = create_session_token("alice", now=1_000, ttl=60, secret=b"one")
        payload = verify_session_token(token, now=1_030, secret=b"two")
        self.assertIsNone(payload)

    def test_malformed_token_is_rejected(self):
        self.assertIsNone(verify_session_token("not-a-token"))
        self.assertIsNone(verify_session_token("a.b.c"))
        self.assertIsNone(verify_session_token(None))

    def test_old_session_version_is_rejected(self):
        token, _ = create_session_token("alice", now=1_000, ttl=60, secret=b"one", version=1)
        self.assertIsNotNone(
            verify_session_token(token, now=1_030, secret=b"one", min_version=1)
        )
        self.assertIsNone(
            verify_session_token(token, now=1_030, secret=b"one", min_version=2)
        )

    def test_signing_key_is_not_derived_from_the_password(self):
        with patch.dict(os.environ, CREDENTIALS, clear=True):
            derived = hashlib.sha256(
                b"aqi-session-v1:alice:correct horse"
            ).digest()
            self.assertNotEqual(session_secret(), derived)
            self.assertEqual(len(session_secret()), 32)


class CredentialTests(unittest.TestCase):
    def test_auth_requires_both_values(self):
        with patch.dict(os.environ, {"AQI_USERNAME": "alice"}, clear=True):
            # A half-configured deployment fails closed instead of exposing the API.
            self.assertTrue(auth_enabled())
        with patch.dict(os.environ, {"AQI_PASSWORD": "secret"}, clear=True):
            self.assertTrue(auth_enabled())
        with patch.dict(os.environ, {}, clear=True):
            # Missing both credentials also fails closed unless explicitly opted out.
            self.assertTrue(auth_enabled())
        with patch.dict(os.environ, {"AQI_AUTH_DISABLED": "1"}, clear=True):
            self.assertFalse(auth_enabled())
        with patch.dict(os.environ, CREDENTIALS, clear=True):
            self.assertTrue(auth_enabled())

    def test_credentials_match(self):
        with patch.dict(os.environ, CREDENTIALS, clear=True):
            self.assertTrue(credentials_match("alice", "correct horse"))
            self.assertFalse(credentials_match("alice", "wrong"))
            self.assertFalse(credentials_match("bob", "correct horse"))

    def test_non_ascii_credentials_do_not_raise(self):
        with patch.dict(
            os.environ,
            {"AQI_USERNAME": "álîce", "AQI_PASSWORD": "pässwörd"},
            clear=True,
        ):
            self.assertTrue(credentials_match("álîce", "pässwörd"))
            self.assertFalse(credentials_match("alice", "pässwörd"))
            self.assertFalse(credentials_match("álîce", "wrong"))

    def test_basic_header(self):
        encoded = base64.b64encode(b"alice:correct horse").decode()
        with patch.dict(os.environ, CREDENTIALS, clear=True):
            self.assertTrue(basic_token_matches(f"Basic {encoded}"))
            self.assertFalse(basic_token_matches("Bearer token"))
            self.assertFalse(basic_token_matches("Basic !!!"))

    def test_session_days_are_clamped(self):
        with patch.dict(os.environ, {"AQI_SESSION_DAYS": "0"}, clear=True):
            self.assertEqual(session_days(), 1)
        with patch.dict(os.environ, {"AQI_SESSION_DAYS": "9999"}, clear=True):
            self.assertEqual(session_days(), 365)
        with patch.dict(os.environ, {"AQI_SESSION_DAYS": "nope"}, clear=True):
            self.assertEqual(session_days(), 30)


if __name__ == "__main__":
    unittest.main()
