from app.auth import decode_session, email_allowed, encode_session
from app.config import Settings


def test_session_roundtrip_and_allowlist():
    settings = Settings(
        session_secret="test-secret",
        google_allowed_emails=["owner@gmail.com"],
        google_allowed_domains=["company.com"],
    )
    token = encode_session(settings, "owner@gmail.com")
    assert decode_session(settings, token) == "owner@gmail.com"
    assert decode_session(settings, token + "x") is None

    blocked = Settings(
        session_secret="test-secret", google_allowed_emails=["other@gmail.com"]
    )
    assert decode_session(blocked, token) is None
    wrong_secret = Settings(
        session_secret="other-secret", google_allowed_emails=["owner@gmail.com"]
    )
    assert decode_session(wrong_secret, token) is None
    assert email_allowed(settings, "user@company.com") is True
    assert email_allowed(settings, "user@elsewhere.com") is False
