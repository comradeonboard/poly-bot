import time

from app.config import Settings
from app.models import Market, Position, Quote
from app.strategy import Strategy


def make_settings() -> Settings:
    return Settings(mode="paper", min_history=8, momentum_window=10, min_momentum=0.05,
                    min_imbalance=0.1, min_confidence=0.5)


def make_market(now: float) -> Market:
    return Market(
        id="1", question="Bitcoin Up or Down", slug="btc-updown-5m-1",
        condition_id="0x1", yes_token="yes", no_token="no", volume=5000,
        window_start=now - 60, window_end=now + 300, category="crypto_5m", asset="btc",
    )


def make_quote() -> Quote:
    return Quote(
        market_id="1", yes_bid=0.60, yes_ask=0.62, no_bid=0.38, no_ask=0.40,
        yes_bid_size=800, yes_ask_size=200, no_bid_size=200, no_ask_size=800,
    )


def test_bullish_momentum_buys_up():
    now = time.time()
    s = Strategy(make_settings())
    history = [(now - (9 - i), 0.50 + i * 0.012) for i in range(10)]
    signal = s.evaluate(make_market(now), make_quote(), history, None, now)
    assert signal.action == "BUY_YES"
    assert signal.confidence > 0.5


def test_flat_market_does_not_trade():
    now = time.time()
    s = Strategy(make_settings())
    history = [(now - i, 0.50) for i in range(10)][::-1]
    signal = s.evaluate(make_market(now), make_quote(), history, None, now)
    assert signal.action == "HOLD"


def test_forced_exit_before_resolution():
    now = time.time()
    market = make_market(now)
    market.window_end = now + 10
    position = Position("1", "Bitcoin Up or Down", "YES", 10, 0.5, 5, now - 30,
                        window_end=market.window_end)
    signal = Strategy(make_settings()).evaluate(
        market, make_quote(), [(now, 0.6)], position, now
    )
    assert signal.action == "EXIT"
    assert "forced" in signal.reason


def test_window_too_new_is_not_tradable():
    now = time.time()
    market = make_market(now)
    market.window_start = now - 2
    ok, reason = Strategy(make_settings()).is_tradable(market, make_quote(), now)
    assert not ok
    assert "new" in reason
