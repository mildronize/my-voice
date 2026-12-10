"""Secret files, widget tokens and the webhook signature."""
import hashlib
import hmac
import secrets
from pathlib import Path

TOKEN_TTL = 15 * 60
MAX_SKEW = 300


def read_secret(path: str | Path) -> str:
    """A secret file's content, whitespace trimmed. Refuses files others can read."""
    p = Path(path).expanduser()
    if p.stat().st_mode & 0o077:
        raise ValueError(f"{p}: secret file must not be accessible to group or others (chmod 0600)")
    value = p.read_text(encoding="utf-8").strip()
    if not value:
        raise ValueError(f"{p}: secret file is empty")
    return value


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def mint_token() -> tuple[str, str]:
    """(token for the widget, hash to store)."""
    token = secrets.token_urlsafe(32)
    return token, token_hash(token)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def sign_webhook(secret: str, timestamp: str, body: bytes) -> str:
    return hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def webhook_ok(secret: str, timestamp: str, signature: str, body: bytes, now: float) -> bool:
    if not (timestamp.isascii() and timestamp.isdigit()) or abs(now - int(timestamp)) > MAX_SKEW:
        return False
    return same(signature, "sha256=" + sign_webhook(secret, timestamp, body))
