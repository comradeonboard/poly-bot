"""Session cookies and Google OAuth helpers for the local machine UI."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from pathlib import Path

from .config import BASE_DIR, Settings

SESSION_COOKIE = "pb_session"
STATE_COOKIE = "pb_oauth_state"
SESSION_TTL = 7 * 24 * 3600
STATE_TTL = 600


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def session_secret(settings: Settings) -> str:
    """Use the configured secret, or persist a generated one outside git."""
    if settings.session_secret:
        return settings.session_secret
    path = BASE_DIR / "data" / "session-secret.key"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(secrets.token_urlsafe(48), encoding="utf-8")
        try:
            path.chmod(0o600)
        except OSError:
            pass
    return path.read_text(encoding="utf-8").strip()


def encode_session(settings: Settings, email: str) -> str:
    payload = {"email": email.lower(), "exp": int(time.time() + SESSION_TTL)}
    body = _b64encode(json.dumps(payload, separators=(",", ":")).encode())
    signature = _b64encode(
        hmac.new(session_secret(settings).encode(), body.encode(), hashlib.sha256).digest()
    )
    return f"{body}.{signature}"


def decode_session(settings: Settings, token: str | None) -> str | None:
    if not token or "." not in token:
        return None
    body, signature = token.rsplit(".", 1)
    expected = _b64encode(
        hmac.new(session_secret(settings).encode(), body.encode(), hashlib.sha256).digest()
    )
    if not hmac.compare_digest(signature, expected):
        return None
    try:
        payload = json.loads(_b64decode(body))
        email = str(payload["email"]).lower()
        expired = int(payload["exp"]) <= time.time()
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None
    if expired or not email_allowed(settings, email):
        return None
    return email


def email_allowed(settings: Settings, email: str) -> bool:
    email = email.lower().strip()
    if not email:
        return False
    if email in {item.lower().strip() for item in settings.google_allowed_emails}:
        return True
    domain = email.rsplit("@", 1)[-1]
    return domain in {item.lower().strip().lstrip("@") for item in settings.google_allowed_domains}


def make_state() -> str:
    return secrets.token_urlsafe(24)
