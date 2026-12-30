import json
import logging
from decimal import Decimal

import httpx

from tests.conftest import load_fixture
from umbrella.adapters.pricebuddy import PriceBuddyClient, parse_product


def test_product_parser_accepts_documented_shape(caplog):
    with caplog.at_level(logging.WARNING):
        product = parse_product(load_fixture("product_detail.json"))
    assert product.id == "42"
    assert product.title == "Dishwasher Detergent Pods"
    assert len(product.price_cache) == 1
    entry = product.price_cache[0]
    assert entry.url_id == "7"
    assert entry.price == Decimal("19.99")
    assert entry.in_stock is True
    assert "unexpected_future_field" in caplog.text


def test_product_parser_tolerates_minor_shape_differences():
    payload = {
        "data": {
            "product_id": 42,
            "title": "Pods",
            "prices": [
                {
                    "link_id": 7,
                    "buy_url": "https://example.com/pods",
                    "current_price": "19.99",
                    "stock_status": "InStock",
                }
            ],
        }
    }
    product = parse_product(payload)
    assert product.id == "42"
    assert product.price_cache[0].url_id == "7"
    assert product.price_cache[0].in_stock is True


async def test_client_requests_product_list_detail_and_meta_extraction():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url, request.headers.get("authorization")))
        if request.url.path == "/api/products":
            return httpx.Response(200, json=load_fixture("product_list.json"))
        if request.url.path == "/api/products/42":
            assert request.url.params["include"] == "insights"
            return httpx.Response(200, json=load_fixture("product_detail.json"))
        if request.url.path == "/api/meta-extraction":
            assert json.loads(request.content)["url"] == "https://example.com/pods"
            return httpx.Response(200, json=load_fixture("meta_extraction.json"))
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with PriceBuddyClient(
        "http://pricebuddy.test", "secret-token", transport=transport
    ) as client:
        products = await client.list_products()
        detail = await client.get_product(42, include_insights=True)
        meta = await client.preview_meta_extraction("https://example.com/pods")

    assert products[0].id == "42"
    assert detail.price_cache[0].price == Decimal("19.99")
    assert meta["price"] == 19.99
    assert all(call[2] == "Bearer secret-token" for call in calls)
