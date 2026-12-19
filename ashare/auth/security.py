"""Password and session primitives for the V1.2.0 account layer."""
from __future__ import annotations
import base64, hashlib, hmac, secrets
from datetime import datetime, timedelta, timezone

_ITERATIONS = 310_000

def hash_password(password: str) -> str:
    if not isinstance(password, str) or not 10 <= len(password) <= 256:
        raise ValueError("密码长度必须为 10–256 个字符")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _ITERATIONS)
    return "pbkdf2_sha256$" + str(_ITERATIONS) + "$" + base64.urlsafe_b64encode(salt).decode() + "$" + base64.urlsafe_b64encode(digest).decode()

def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt_text, digest_text = encoded.split("$", 3)
        if algorithm != "pbkdf2_sha256": return False
        rounds = int(iterations)
        salt = base64.urlsafe_b64decode(salt_text.encode())
        expected = base64.urlsafe_b64decode(digest_text.encode())
        if not 100_000 <= rounds <= 1_000_000 or len(salt) < 16 or len(expected) != 32:
            return False
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds)
        return hmac.compare_digest(actual, expected)
    except (AttributeError, TypeError, ValueError):
        return False

def issue_session_token() -> str:
    return secrets.token_urlsafe(32)

def session_expiry(hours: int = 24) -> datetime:
    if not 1 <= hours <= 720: raise ValueError("会话有效期必须在 1 小时至 30 天之间")
    return datetime.now(timezone.utc) + timedelta(hours=hours)
