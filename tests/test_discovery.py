import httpx

from app.config import Settings
from app.discovery import MarketDiscovery


def test_parse_up_down_event():
    client = httpx.AsyncClient()
    discovery = MarketDiscovery(Settings(), client)
    event = {
        "id": "42", "title": "Bitcoin Up or Down - November 27", "slug": "btc-updown-5m-1795773300",
        "endDate": "2026-11-27T10:00:00Z", "startDate": "2026-11-27T09:55:00Z", "closed": False,
    }
    row = {
        "id": "7", "question": "Bitcoin Up or Down", "conditionId": "0xabc",
        "outcomes": '["Up","Down"]',
        "clobTokenIds": '["111","222"]',
        "volume": "9000", "liquidity": "4000", "endDate": event["endDate"],
        "active": True, "closed": False,
    }
    market = discovery._to_market(row, event, "crypto_5m", "btc", 300)
    assert market is not None
    assert market.yes_token == "111"
    assert market.no_token == "222"
    assert market.category == "crypto_5m"
    assert market.window_seconds == 300
    assert market.window_end > market.window_start
