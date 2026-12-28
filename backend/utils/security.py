import hashlib
import hmac
import secrets
from datetime import datetime, timedelta

from jose import jwt

from ..config import settings


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120_000).hex()
    return f"{salt}${digest}"


def verify_password(password: str, password_hash: str) -> bool:
    try:
        salt, digest = password_hash.split("$", 1)
        candidate = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120_000).hex()
        return secrets.compare_digest(candidate, digest)
    except (ValueError, AttributeError):
        return False


def token_fingerprint(password_hash: str) -> str:
    """A short keyed code for the current password; it changes when the password does and reveals nothing about it."""
    return hmac.new(settings.jwt_secret.encode(), password_hash.encode(), hashlib.sha256).hexdigest()[:16]


def create_access_token(subject: str, password_hash: str | None = None) -> str:
    """Pass password_hash so the token stops working when that password is changed."""
    claims = {"sub": subject, "exp": datetime.utcnow() + timedelta(minutes=settings.access_token_minutes)}
    if password_hash is not None:
        claims["pwd"] = token_fingerprint(password_hash)
    return jwt.encode(claims, settings.jwt_secret, algorithm=settings.jwt_algorithm)
