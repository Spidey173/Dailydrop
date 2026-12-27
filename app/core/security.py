"""
Security utilities:
- Argon2id password hashing with transparent parameter rehash verification.
- Signed JWT access tokens (strict algorithm allowlist).
- CSRF token generation & constant-time validation for cookie-based browser sessions.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
from typing import Any, Dict, Optional, Tuple
import uuid

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
import jwt
from jwt import PyJWTError

from app.core.config import Settings, get_settings

_password_hasher = PasswordHasher(
    time_cost=2,
    memory_cost=65536,
    parallelism=2,
    hash_len=32,
    salt_len=16,
)


def hash_password(plain_password: str) -> str:
    """Hash a password using Argon2id."""
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, stored_hash: str) -> Tuple[bool, bool]:
    """
    Verify a plain password against a stored Argon2id hash.

    Returns:
        (is_valid, needs_rehash)
    """
    if not plain_password or not stored_hash:
        return False, False

    if stored_hash.startswith("$argon2"):
        try:
            _password_hasher.verify(stored_hash, plain_password)
            return True, _password_hasher.check_needs_rehash(stored_hash)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False, False

    if stored_hash.startswith("scrypt:"):
        try:
            method, salt, expected_hex = stored_hash.split("$", 2)
            _, n_str, r_str, p_str = method.split(":")
            dk = hashlib.scrypt(
                plain_password.encode("utf-8"),
                salt=salt.encode("utf-8"),
                n=int(n_str),
                r=int(r_str),
                p=int(p_str),
                maxmem=132 * 1024 * 1024,
                dklen=64,
            )
            return hmac.compare_digest(dk.hex(), expected_hex), False
        except (ValueError, TypeError):
            return False, False

    return False, False


def create_access_token(
    *,
    user_id: int,
    email: str,
    role: str,
    name: str,
    settings: Optional[Settings] = None,
    expires_delta: Optional[timedelta] = None,
) -> Tuple[str, int]:
    """
    Create a signed JWT access token.
    Returns (encoded_jwt, expires_in_seconds).
    """
    cfg = settings or get_settings()
    now = datetime.now(timezone.utc)
    delta = expires_delta or timedelta(minutes=cfg.ACCESS_TOKEN_EXPIRE_MINUTES)
    exp = now + delta

    payload: Dict[str, Any] = {
        "sub": str(user_id),
        "email": email,
        "role": role,
        "name": name,
        "type": "access",
        "jti": uuid.uuid4().hex,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    token = jwt.encode(payload, cfg.jwt_signing_key, algorithm=cfg.JWT_ALGORITHM)
    return token, int(delta.total_seconds())


def decode_access_token(token: str, settings: Optional[Settings] = None) -> Dict[str, Any]:
    """
    Verify JWT signature, expiration, algorithm, and token type.
    Raises jwt.PyJWTError or ValueError on invalid/expired token.
    """
    cfg = settings or get_settings()
    payload = jwt.decode(
        token,
        cfg.jwt_signing_key,
        algorithms=[cfg.JWT_ALGORITHM],
        options={"require": ["sub", "exp", "iat", "type", "role"]},
    )
    if payload.get("type") != "access":
        raise ValueError("Invalid token type; expected access token.")
    return payload


def generate_csrf_token(session_seed: str, settings: Optional[Settings] = None) -> str:
    """Generate an HMAC-SHA256 CSRF token bound to the browser session seed."""
    cfg = settings or get_settings()
    mac = hmac.new(
        cfg.SECRET_KEY.encode("utf-8"),
        f"csrf:{session_seed}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{session_seed}.{mac}"


def verify_csrf_token(token: str, expected_seed: str, settings: Optional[Settings] = None) -> bool:
    """Constant-time verification of a CSRF token against the session seed."""
    if not token or not expected_seed:
        return False
    expected = generate_csrf_token(expected_seed, settings=settings)
    return hmac.compare_digest(token, expected)


__all__ = [
    "PyJWTError",
    "hash_password",
    "verify_password",
    "create_access_token",
    "decode_access_token",
    "generate_csrf_token",
    "verify_csrf_token",
]
