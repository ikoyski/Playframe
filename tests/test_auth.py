import hashlib
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from app.auth import AppAuthGate, is_same_origin


class AppAuthGateTests(unittest.TestCase):
    def setUp(self):
        password_hash = hashlib.sha256("correct horse battery staple".encode("utf-8")).hexdigest()
        self.gate = AppAuthGate(
            password_hash=password_hash,
            session_secret="test-session-secret-" + ("x" * 32),
            cookie_secure=True,
        )

    def test_password_hash_matches_jarvis_sha256_format(self):
        self.assertTrue(self.gate.verify_password("correct horse battery staple"))
        self.assertFalse(self.gate.verify_password("incorrect"))
        self.assertFalse(self.gate.verify_password(""))

    def test_signed_session_is_valid_until_expiry(self):
        token = self.gate.create_session(now=1_000)
        self.assertTrue(self.gate.is_valid_session(token, now=1_001))
        self.assertFalse(self.gate.is_valid_session(token, now=1_000 + 12 * 60 * 60))

    def test_session_signature_cannot_be_modified(self):
        token = self.gate.create_session(now=1_000)
        tampered = token[:-1] + ("0" if token[-1] != "0" else "1")
        self.assertFalse(self.gate.is_valid_session(tampered, now=1_001))

    def test_revoked_session_is_rejected(self):
        token = self.gate.create_session(now=1_000)
        self.gate.revoke_session(token)
        self.assertFalse(self.gate.is_valid_session(token, now=1_001))

    def test_failed_logins_are_rate_limited_after_five_attempts(self):
        for _ in range(5):
            self.gate.record_failed_login("192.0.2.10", now=100)
        self.assertGreater(self.gate.login_retry_after("192.0.2.10", now=101), 0)
        self.assertEqual(self.gate.login_retry_after("192.0.2.10", now=1_000), 0)

    def test_successful_login_clears_failed_attempts(self):
        for _ in range(3):
            self.gate.record_failed_login("192.0.2.11", now=100)
        self.gate.clear_login_attempts("192.0.2.11")
        self.assertEqual(self.gate.login_retry_after("192.0.2.11", now=101), 0)

    def test_same_origin_check(self):
        self.assertTrue(is_same_origin("https://playframe.example:9449", "playframe.example:9449"))
        self.assertFalse(is_same_origin("https://attacker.example", "playframe.example:9449"))
        self.assertTrue(is_same_origin(None, "playframe.example:9449"))


if __name__ == "__main__":
    unittest.main()
