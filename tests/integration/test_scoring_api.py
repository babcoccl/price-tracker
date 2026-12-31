from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from tests.unit.test_scoring import add_observation, seed_product
from umbrella.api.deps import get_notifier
from umbrella.main import app


class RecordingNotifier:
    channel = "ntfy"

    def __init__(self):
        self.messages = []

    async def send(self, title, body, *, priority="default", tags=None, click_url=None):
        self.messages.append((title, body, priority, tags, click_url))
        return True


async def seed_scored_product(session_factory):
    async with session_factory() as session:
        _, product, listing = await seed_product(session, target=Decimal("0.25"))
        from umbrella.models import Retailer

        retailer = await session.get(Retailer, listing.retailer_id)
        await add_observation(session, product, listing, retailer, unit_price="0.20")
        await session.commit()
        return product.id, listing.retailer_id


@pytest.mark.asyncio
async def test_product_score_and_deals_endpoints(client, session_factory):
    product_id, _ = await seed_scored_product(session_factory)

    score_response = await client.get(f"/api/products/{product_id}/score?days=30")
    assert score_response.status_code == 200
    score = score_response.json()
    assert score["canonical_product_id"] == product_id
    assert score["verdict"] == "stock_up"
    assert score["effective_unit_price"] == "0.2000"
    assert len(score["history"]) == 1

    deals_response = await client.get("/api/deals", params={"verdict": "stock_up"})
    assert deals_response.status_code == 200
    deals = deals_response.json()
    assert [deal["canonical_product_id"] for deal in deals] == [product_id]

    empty_response = await client.get("/api/deals", params={"verdict": "fake_sale"})
    assert empty_response.status_code == 200
    assert empty_response.json() == []


@pytest.mark.asyncio
async def test_promo_crud_and_virtual_stacking_through_api(client, session_factory):
    product_id, retailer_id = await seed_scored_product(session_factory)
    now = datetime.now(UTC)
    payload = {
        "retailer_id": retailer_id,
        "source": "manual",
        "raw_title": "25% off sitewide",
        "discount_type": "percent_off",
        "discount_value": "25.00",
        "scope_type": "sitewide",
        "scope_keywords": [],
        "promo_code": "SAVE25",
        "starts_at": (now - timedelta(hours=1)).isoformat(),
        "expires_at": (now + timedelta(days=1)).isoformat(),
    }

    create_response = await client.post("/api/promos", json=payload)
    assert create_response.status_code == 201
    promo_id = create_response.json()["id"]

    list_response = await client.get("/api/promos")
    assert list_response.status_code == 200
    assert [promo["id"] for promo in list_response.json()] == [promo_id]

    score_response = await client.get(f"/api/products/{product_id}/score")
    score = score_response.json()
    assert score["virtual_stacked_unit_price"] == "0.1500"
    assert score["applied_promo"]["promo_code"] == "SAVE25"

    patch_response = await client.patch(f"/api/promos/{promo_id}", json={"promo_code": "NEW25"})
    assert patch_response.status_code == 200
    assert patch_response.json()["promo_code"] == "NEW25"

    delete_response = await client.delete(f"/api/promos/{promo_id}")
    assert delete_response.status_code == 204
    assert (await client.get("/api/promos")).json() == []


@pytest.mark.asyncio
async def test_notification_test_endpoint_uses_configured_notifier(client):
    notifier = RecordingNotifier()
    app.dependency_overrides[get_notifier] = lambda: notifier

    response = await client.post("/api/notifications/test")

    assert response.status_code == 200
    assert response.json() == {
        "sent": True,
        "channel": "ntfy",
        "detail": "delivered",
    }
    assert len(notifier.messages) == 1


@pytest.mark.asyncio
async def test_digest_dry_run_endpoint(client, session_factory):
    await seed_scored_product(session_factory)

    response = await client.post("/api/notifications/digest", params={"dry_run": "true"})

    assert response.status_code == 200
    payload = response.json()
    assert payload["sent"] is False
    assert payload["skipped_empty"] is False
    assert len(payload["payload"]["deals"]) == 1


@pytest.mark.asyncio
async def test_pricebuddy_webhook_triggers_instant_stock_up_alert(
    client, session_factory, seeded_listing
):
    async with session_factory() as session:
        from umbrella.models import CanonicalProduct

        product = await session.get(CanonicalProduct, seeded_listing["product_id"])
        product.target_unit_price = Decimal("0.40")
        await session.commit()
    notifier = RecordingNotifier()
    app.dependency_overrides[get_notifier] = lambda: notifier

    response = await client.post(
        "/hooks/pricebuddy",
        json={"product_id": "42"},
        headers={"X-Webhook-Secret": "test-secret"},
    )

    assert response.status_code == 200
    assert response.json()["inserted"] == 1
    assert len(notifier.messages) == 1
    assert notifier.messages[0][0] == "Stock up: Detergent pods"
