import asyncio
from pathlib import Path

from app.brokers import PaperBroker
from app.config import Settings
from app.models import Market, Quote


def test_paper_buy_sell_round_trip(tmp_path: Path):
    settings = Settings(bankroll=100, max_trade=20)
    broker = PaperBroker(settings, tmp_path / "state.json")
    market = Market("m1", "Up or Down", "slug", "0x", "yes", "no")
    quote = Quote(
        market_id="m1", yes_bid=0.58, yes_ask=0.60, no_bid=0.40, no_ask=0.42,
        depth={
            "yes_asks": [[0.60, 100], [0.62, 100]],
            "yes_bids": [[0.58, 100]],
            "no_asks": [[0.42, 100]],
            "no_bids": [[0.40, 100]],
        },
    )

    async def scenario():
        buy = await broker.buy(market, "YES", 20, quote, "test")
        assert buy.amount > 0
        assert abs(broker.cash - (100 - buy.amount)) < 1e-6
        sell = await broker.sell(broker.positions["m1"], quote, "test")
        assert sell.action == "SELL"
        assert not broker.positions

    asyncio.run(scenario())
