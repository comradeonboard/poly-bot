import asyncio
from pathlib import Path

from app.brokers import PaperBroker
from app.config import Settings
from app.maker import Inventory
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


def test_paper_maker_fill_and_merge(tmp_path: Path):
    settings = Settings(bankroll=100)
    broker = PaperBroker(settings, tmp_path / "maker-state.json")
    market = Market("m2", "BTC Up or Down", "slug", "0xcid", "yes", "no")
    inv = Inventory("m2", condition_id="0xcid", yes_token="yes", no_token="no")
    quote = Quote(
        "m2", yes_bid=0.42, yes_ask=0.43, no_bid=0.56, no_ask=0.57,
        yes_ask_size=100, no_ask_size=100,
    )

    async def scenario():
        await broker.place_quotes(market, 0.44, 0.58, 10, quote)
        cost = await broker.sync_fills(market, inv, quote)
        assert cost > 0
        assert inv.yes_shares > 0 and inv.no_shares > 0
        inv.add("YES", 5, 2.0)
        inv.add("NO", 5, 2.9)
        pnl = await broker.merge(market, inv)
        assert pnl < 0
        assert inv.pairs < 10

    asyncio.run(scenario())
