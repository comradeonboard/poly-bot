import pytest

from app.config import Settings


def test_live_is_locked_without_explicit_unlock(monkeypatch):
    for name in (
        "PB_MODE", "PB_ALLOW_LIVE", "POLYMARKET_PRIVATE_KEY", "PB_CORS_ORIGINS",
        "PB_CATEGORIES", "PB_CRYPTO_ASSETS", "PB_COMMODITY_ASSETS", "PB_UI_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)
    settings = Settings.from_env()
    assert settings.allow_live is False
    assert settings.mode == "paper"
    with pytest.raises(ValueError, match="unlock"):
        Settings(mode="live", allow_live=settings.allow_live).validate()


def test_live_unlock_requires_private_key(monkeypatch):
    monkeypatch.setenv("PB_MODE", "live")
    monkeypatch.setenv("PB_ALLOW_LIVE", "true")
    monkeypatch.delenv("POLYMARKET_PRIVATE_KEY", raising=False)
    with pytest.raises(ValueError, match="POLYMARKET_PRIVATE_KEY"):
        Settings.from_env().validate()
