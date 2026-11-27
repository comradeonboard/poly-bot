import pytest

from app.config import Settings


def test_live_is_default_and_unlocked(monkeypatch):
    for name in (
        "PB_MODE", "PB_ALLOW_LIVE", "POLYMARKET_PRIVATE_KEY", "PB_CORS_ORIGINS",
        "PB_CATEGORIES", "PB_CRYPTO_ASSETS", "PB_COMMODITY_ASSETS", "PB_UI_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)
    settings = Settings.from_env()
    assert settings.mode == "live"
    assert settings.allow_live is True
    assert settings.strategy == "pair"
    assert settings.taker_fee_buffer == 0.035


def test_live_requires_private_key(monkeypatch):
    monkeypatch.delenv("POLYMARKET_PRIVATE_KEY", raising=False)
    with pytest.raises(ValueError, match="POLYMARKET_PRIVATE_KEY"):
        Settings.from_env().validate()


def test_private_key_allows_live_start(monkeypatch):
    monkeypatch.setenv("POLYMARKET_PRIVATE_KEY", "0x" + "1" * 64)
    settings = Settings.from_env()
    settings.validate()
    assert settings.mode == "live"


def test_bad_strategy_rejected(monkeypatch):
    monkeypatch.setenv("PB_STRATEGY", "guess")
    monkeypatch.setenv("POLYMARKET_PRIVATE_KEY", "0x" + "1" * 64)
    with pytest.raises(ValueError, match="PB_STRATEGY"):
        Settings.from_env().validate()
