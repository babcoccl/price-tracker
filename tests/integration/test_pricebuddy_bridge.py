from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select

from umbrella.models import PriceObservation, TrackedListing


async def test_webhook_rejects_bad_secret(client, seeded_listing):
    response = await client.post("/hooks/pricebuddy", json={"product_id": 42})
    assert response.status_code == 401


async def test_webhook_accepts_form_and_inserts_observation(client, db_session, seeded_listing):
    response = await client.post(
        "/hooks/pricebuddy",
        data={"product_id": "42", "title": "Price changed"},
        headers={"X-Webhook-Secret": "test-secret"},
    )
    assert response.status_code == 200
    assert response.json()["inserted"] == 1

    result = await db_session.execute(select(PriceObservation))
    observation = result.scalar_one()
    assert observation.listing_id == seeded_listing["listing_id"]
    assert observation.raw_price == Decimal("19.99")
    assert observation.pack_qty == Decimal("84")
    assert observation.base_unit_qty == Decimal("84.000000")
    assert observation.source == "pricebuddy_webhook"
    assert observation.in_stock is True
    assert observation.metadata_json["pricebuddy_product_id"] == "42"


async def test_webhook_ignores_deactivated_listing(client, db_session, seeded_listing):
    listing = await db_session.get(TrackedListing, seeded_listing["listing_id"])
    listing.active = False
    await db_session.commit()

    response = await client.post(
        "/hooks/pricebuddy",
        json={"product_id": 42},
        headers={"X-Webhook-Secret": "test-secret"},
    )
    assert response.status_code == 200
    assert response.json()["processed"] == 0
    result = await db_session.execute(select(PriceObservation))
    assert result.scalars().all() == []


async def test_webhook_ignores_untracked_product_id(client, db_session, seeded_listing):
    response = await client.post(
        "/hooks/pricebuddy",
        json={"product_id": 999},
        headers={"X-Webhook-Secret": "test-secret"},
    )
    assert response.status_code == 200
    assert response.json()["processed"] == 0
    result = await db_session.execute(select(PriceObservation))
    assert result.scalars().all() == []


async def test_webhook_pack_size_text_is_not_a_product_id(client, seeded_listing):
    response = await client.post(
        "/hooks/pricebuddy",
        json={"title": "Product 12-pack is on sale"},
        headers={"X-Webhook-Secret": "test-secret"},
    )
    assert response.status_code == 200
    assert response.json()["inserted"] == 1


async def test_webhook_falls_back_when_references_do_not_match(client, seeded_listing):
    response = await client.post(
        "/hooks/pricebuddy",
        json={
            "title": "Price changed",
            "body": "See https://unrelated.example.com/product for details",
        },
        headers={"X-Webhook-Secret": "test-secret"},
    )
    assert response.status_code == 200
    assert response.json()["inserted"] == 1


async def test_webhook_enforces_sanity_bounds(client, db_session, seeded_listing):
    listing = await db_session.get(TrackedListing, seeded_listing["listing_id"])
    listing.ignore_price_below = Decimal("20.00")
    await db_session.commit()

    response = await client.post(
        "/hooks/pricebuddy",
        json={"product_id": 42},
        headers={"X-Webhook-Secret": "test-secret"},
    )
    assert response.status_code == 200
    assert response.json()["rejected"] == 1
    result = await db_session.execute(select(PriceObservation))
    assert result.scalars().all() == []


async def test_manual_sync_links_unmapped_listing_by_pricebuddy_url(
    client, db_session, seeded_listing
):
    listing = await db_session.get(TrackedListing, seeded_listing["listing_id"])
    listing.pricebuddy_product_id = None
    listing.pricebuddy_link_id = None
    await db_session.commit()

    response = await client.post("/api/sync/pricebuddy")
    assert response.json()["inserted"] == 1
    await db_session.refresh(listing)
    assert listing.pricebuddy_product_id == "42"
    assert listing.pricebuddy_link_id == "7"


async def test_manual_sync_deduplicates_for_24_hours(client, db_session, seeded_listing):
    headers = {"X-Webhook-Secret": "test-secret"}
    first = await client.post("/api/sync/pricebuddy", headers=headers)
    second = await client.post("/api/sync/pricebuddy", headers=headers)
    assert first.json()["inserted"] == 1
    assert second.json()["skipped"] == 1

    result = await db_session.execute(select(PriceObservation))
    observation = result.scalar_one()
    observation.observed_at = datetime.now(UTC) - timedelta(hours=25)
    await db_session.commit()

    third = await client.post("/api/sync/pricebuddy")
    assert third.json()["inserted"] == 1
    result = await db_session.execute(select(PriceObservation))
    assert len(result.scalars().all()) == 2


async def test_manual_sync_inserts_on_stock_or_price_change(
    client, db_session, seeded_listing, fake_pricebuddy
):
    first = await client.post("/api/sync/pricebuddy")
    assert first.json()["inserted"] == 1

    payload = fake_pricebuddy.payload
    payload["data"]["price_cache"][0]["availability"] = "out_of_stock"
    second = await client.post("/api/sync/pricebuddy")
    assert second.json()["inserted"] == 1

    payload["data"]["price_cache"][0]["availability"] = "in_stock"
    payload["data"]["price_cache"][0]["price"] = 18.99
    third = await client.post("/api/sync/pricebuddy")
    assert third.json()["inserted"] == 1


class RecordingNotifier:
    channel = "ntfy"

    def __init__(self):
        self.messages = []

    async def send(self, title, body, *, priority="default", tags=None, click_url=None):
        self.messages.append((title, body, priority, tags, click_url))
        return True


async def test_reconciliation_sync_triggers_instant_stock_up_alert(
    db_session, fake_pricebuddy, seeded_listing
):
    from decimal import Decimal

    from umbrella.models import CanonicalProduct
    from umbrella.services.sync import sync_all_listings

    product = await db_session.get(CanonicalProduct, seeded_listing["product_id"])
    product.target_unit_price = Decimal("0.40")
    await db_session.commit()
    notifier = RecordingNotifier()

    stats = await sync_all_listings(db_session, fake_pricebuddy, notifier=notifier)

    assert stats["inserted"] == 1
    assert len(notifier.messages) == 1
    assert notifier.messages[0][0] == "Stock up: Detergent pods"


async def test_manual_sync_registers_unmapped_listing_missing_from_pricebuddy(
    client, db_session, seeded_listing, fake_pricebuddy
):
    listing = await db_session.get(TrackedListing, seeded_listing["listing_id"])
    listing.pricebuddy_product_id = None
    listing.pricebuddy_link_id = None
    await db_session.commit()
    fake_pricebuddy.payload["data"]["price_cache"][0]["url"] = "https://example.com/other"
    calls = []
    original_create = fake_pricebuddy.create_product_or_link

    async def recording_create(title, url, product_id=None, **fields):
        calls.append((title, url, product_id, fields))
        return await original_create(title, url, product_id=product_id, **fields)

    fake_pricebuddy.create_product_or_link = recording_create

    response = await client.post("/api/sync/pricebuddy")
    assert response.status_code == 200
    assert calls == [("Detergent pods", listing.url, None, {})]
    await db_session.refresh(listing)
    assert listing.pricebuddy_product_id == "42"
    assert listing.pricebuddy_link_id is None
