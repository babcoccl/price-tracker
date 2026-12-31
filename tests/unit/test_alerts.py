from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from tests.unit.test_scoring import add_observation, add_promo, seed_product
from umbrella.adapters.notifier import NoOpNotifier, build_notifier
from umbrella.config import Settings
from umbrella.models import NotificationLog, Retailer
from umbrella.services.alerts import maybe_send_instant_alert, send_household_digest
from umbrella.services.scoring import utcnow


class RecordingNotifier:
    channel = "ntfy"

    def __init__(self, succeed=True):
        self.succeed = succeed
        self.messages = []

    async def send(self, title, body, *, priority="default", tags=None, click_url=None):
        self.messages.append(
            {
                "title": title,
                "body": body,
                "priority": priority,
                "tags": tags,
                "click_url": click_url,
            }
        )
        return self.succeed


async def notification_count(session, tier=None):
    stmt = select(func.count(NotificationLog.id))
    if tier:
        stmt = stmt.where(NotificationLog.tier == tier)
    return await session.scalar(stmt)


@pytest.mark.asyncio
async def test_instant_stock_up_alert_has_24_hour_cooldown(db_session):
    _, product, listing = await seed_product(db_session, target=Decimal("0.25"))
    retailer = await db_session.get(Retailer, listing.retailer_id)
    await add_observation(db_session, product, listing, retailer, unit_price="0.20")
    await db_session.commit()
    notifier = RecordingNotifier()

    first = await maybe_send_instant_alert(db_session, notifier, product.id)
    second = await maybe_send_instant_alert(db_session, notifier, product.id)

    assert first is True
    assert second is False
    assert len(notifier.messages) == 1
    assert notifier.messages[0]["priority"] == "high"
    assert await notification_count(db_session, "instant") == 1


@pytest.mark.asyncio
async def test_instant_alert_realerts_on_additional_five_percent_drop(db_session):
    _, product, listing = await seed_product(db_session, target=Decimal("0.25"))
    retailer = await db_session.get(Retailer, listing.retailer_id)
    await add_observation(db_session, product, listing, retailer, unit_price="0.20")
    await db_session.commit()
    notifier = RecordingNotifier()

    assert await maybe_send_instant_alert(db_session, notifier, product.id) is True
    await add_observation(db_session, product, listing, retailer, unit_price="0.19")
    await db_session.commit()

    assert await maybe_send_instant_alert(db_session, notifier, product.id) is True
    assert len(notifier.messages) == 2
    assert await notification_count(db_session, "instant") == 2


@pytest.mark.asyncio
async def test_noop_notifier_is_used_for_placeholder_and_does_not_log(db_session):
    settings = Settings(
        database_url="sqlite+aiosqlite:///:memory:",
        postgres_password="postgres-secret",
        umbrella_secret_key="api-secret",
        webhook_secret="webhook-secret",
        household_passcode="household-passcode",
        ntfy_url="https://ntfy.sh/replace_with_private_topic",
    )
    notifier = build_notifier(settings)
    assert isinstance(notifier, NoOpNotifier)

    _, product, listing = await seed_product(db_session, target=Decimal("0.25"))
    retailer = await db_session.get(Retailer, listing.retailer_id)
    await add_observation(db_session, product, listing, retailer, unit_price="0.20")
    await db_session.commit()

    assert await maybe_send_instant_alert(db_session, notifier, product.id) is False
    assert await notification_count(db_session, "instant") == 0


@pytest.mark.asyncio
async def test_digest_dry_run_returns_payload_without_dispatch(db_session):
    _, product, listing = await seed_product(db_session, target=Decimal("0.25"))
    retailer = await db_session.get(Retailer, listing.retailer_id)
    await add_observation(db_session, product, listing, retailer, unit_price="0.20")
    await add_promo(db_session, retailer, raw_title="25% off everything", promo_code="SAVE25")
    await db_session.commit()
    notifier = RecordingNotifier()

    result = await send_household_digest(db_session, notifier, dry_run=True)

    assert result.sent is False
    assert result.skipped_empty is False
    assert len(result.payload.deals) == 1
    assert result.payload.deals[0].verdict == "stock_up"
    assert len(result.payload.sitewide_promos) == 1
    assert notifier.messages == []


@pytest.mark.asyncio
async def test_digest_dispatch_is_logged(db_session):
    _, product, listing = await seed_product(db_session, target=Decimal("0.25"))
    retailer = await db_session.get(Retailer, listing.retailer_id)
    await add_observation(db_session, product, listing, retailer, unit_price="0.20")
    await db_session.commit()
    notifier = RecordingNotifier()

    result = await send_household_digest(db_session, notifier, dry_run=False)

    assert result.sent is True
    assert len(notifier.messages) == 1
    assert "Detergent" in notifier.messages[0]["body"]
    assert await notification_count(db_session, "digest") == 1


@pytest.mark.asyncio
async def test_empty_digest_is_suppressed(db_session):
    notifier = RecordingNotifier()

    result = await send_household_digest(db_session, notifier, dry_run=False)

    assert result.sent is False
    assert result.skipped_empty is True
    assert notifier.messages == []
    assert await notification_count(db_session, "digest") == 0


@pytest.mark.asyncio
async def test_cooldown_ignores_notifications_older_than_24_hours(db_session):
    _, product, listing = await seed_product(db_session, target=Decimal("0.25"))
    retailer = await db_session.get(Retailer, listing.retailer_id)
    await add_observation(db_session, product, listing, retailer, unit_price="0.20")
    await db_session.commit()
    notifier = RecordingNotifier()
    assert await maybe_send_instant_alert(db_session, notifier, product.id) is True

    log = (await db_session.execute(select(NotificationLog))).scalar_one()
    log.sent_at = utcnow() - timedelta(hours=25)
    await db_session.commit()

    assert await maybe_send_instant_alert(db_session, notifier, product.id) is True
    assert len(notifier.messages) == 2


@pytest.mark.asyncio
async def test_free_virtual_price_is_used_for_cooldown_and_alert_body(db_session):
    _, product, listing = await seed_product(db_session, target=Decimal("0.25"))
    retailer = await db_session.get(Retailer, listing.retailer_id)
    await add_observation(db_session, product, listing, retailer, unit_price="0.20")
    await db_session.commit()
    notifier = RecordingNotifier()
    assert await maybe_send_instant_alert(db_session, notifier, product.id) is True

    await add_promo(
        db_session,
        retailer,
        raw_title="Free with coupon",
        discount_type="percent_off",
        discount_value=Decimal("100"),
    )
    await db_session.commit()

    assert await maybe_send_instant_alert(db_session, notifier, product.id) is True
    assert len(notifier.messages) == 2
    assert "$0.0000/unit" in notifier.messages[1]["body"]
    assert await maybe_send_instant_alert(db_session, notifier, product.id) is False
    assert len(notifier.messages) == 2


@pytest.mark.asyncio
async def test_ignored_sitewide_promo_is_omitted_from_digest(db_session):
    _, product, listing = await seed_product(db_session, target=Decimal("0.25"))
    retailer = await db_session.get(Retailer, listing.retailer_id)
    await add_observation(db_session, product, listing, retailer, unit_price="0.20")
    await add_promo(db_session, retailer, raw_title="Ignored promo", parse_status="ignored")
    await db_session.commit()

    result = await send_household_digest(db_session, RecordingNotifier(), dry_run=True)

    assert len(result.payload.deals) == 1
    assert result.payload.sitewide_promos == []


@pytest.mark.asyncio
async def test_manual_receipt_does_not_suppress_instant_listing_alert(db_session):
    from umbrella.schemas.core import ManualObservationCreate
    from umbrella.services.household import create_manual_observation

    _, product, listing = await seed_product(db_session, target=Decimal("0.25"))
    retailer = await db_session.get(Retailer, listing.retailer_id)
    await add_observation(db_session, product, listing, retailer, unit_price="0.20")
    await create_manual_observation(
        db_session,
        product.id,
        ManualObservationCreate(
            retailer_id=retailer.id,
            raw_price=Decimal("1.00"),
            pack_qty=Decimal("100"),
            pack_unit="count",
        ),
    )
    await db_session.commit()
    notifier = RecordingNotifier()

    assert await maybe_send_instant_alert(db_session, notifier, product.id) is True
    assert len(notifier.messages) == 1
