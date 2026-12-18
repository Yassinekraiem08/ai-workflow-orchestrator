"""
Auth helpers: API key validation and JWT issuance/verification.
"""

from datetime import UTC, datetime, timedelta
from hashlib import sha256

import jwt

from app.config import settings


def _configured_keys() -> set[str]:
    return {k.strip() for k in settings.api_keys.split(",") if k.strip()}


def identity_for_key(key: str) -> str:
    """Stable, opaque owner ID. Configure long, random keys, not passwords."""
    return "key_" + sha256(key.strip().encode()).hexdigest()


def validate_api_key(key: str) -> bool:
    """Returns True if the provided key is in the configured API key list."""
    return key.strip() in _configured_keys()


def create_access_token(api_key: str) -> str:
    """Issues a signed JWT for the given API key. The key itself is not stored in the token."""
    payload = {
        "sub": identity_for_key(api_key),
        "exp": datetime.now(UTC) + timedelta(minutes=settings.jwt_expire_minutes),
        "iat": datetime.now(UTC),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> dict:
    """
    Decodes and validates a JWT. Raises jwt.exceptions.InvalidTokenError
    (including ExpiredSignatureError) on any failure.
    """
    payload = jwt.decode(
        token,
        settings.jwt_secret,
        algorithms=[settings.jwt_algorithm],
        options={"require": ["sub", "iat", "exp"]},
    )
    # Fail closed on old prefix-only tokens and on removal of a configured key.
    if not any(payload["sub"] == identity_for_key(key) for key in _configured_keys()):
        raise jwt.exceptions.InvalidTokenError("Unknown token subject")
    return payload
