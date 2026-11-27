from app.config import Settings
from app.maker import Inventory, can_quote, quote_prices, should_merge
from app.models import Quote


def test_quote_prices_lean_against_inventory():
    settings = Settings(pair_target=0.97, quote_offset=0.01, inventory_skew=0.03,
                        min_price=0.05, max_price=0.95)
    quote = Quote("m", 0.42, 0.44, 0.56, 0.58)
    flat = Inventory("m")
    yes, no = quote_prices(flat, quote, settings)
    assert yes < quote.mid
    assert no < quote.no_mid

    heavy = Inventory("m", yes_shares=20, yes_cost=8, no_shares=5, no_cost=2.5)
    yes2, no2 = quote_prices(heavy, quote, settings)
    assert yes2 < yes
    assert no2 > no


def test_inventory_merge_and_risk_caps():
    settings = Settings(max_exposure=60, max_residual=40, pair_target=0.97, min_merge=5)
    inv = Inventory("m", yes_shares=10, yes_cost=6.0,
                    no_shares=6, no_cost=4.0)
    assert inv.pairs == 6
    assert abs(inv.pair_cost - (0.6 + 2 / 3)) < 1e-9
    assert can_quote(inv, settings, False)[0] is False
    assert should_merge(inv, settings) is True
    pnl = inv.merge(5)
    assert inv.pairs == 1
    assert pnl < 0
    assert can_quote(inv, settings, False)[0] is True
