from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from umbrella.models import CanonicalProduct, PriceObservation, PromoEvent, Retailer, TrackedListing
from umbrella.services.scoring import empirical_percentile, median_90d, score_product


def utcnow() -> datetime:
    return datetime.now(UTC)


async def seed_product(session, *, target=None, category="laundry", brands=None):
    retailer = Retailer(
        name="Target",
        domain="target.test",
        flat_shipping=Decimal("0"),
        estimated_tax_rate=Decimal("0"),
    )
    product = CanonicalProduct(
        name="Detergent",
        category=category,
        base_unit="count",
        target_unit_price=target,
        brand_keywords=brands or [],
    )
    session.add_all([retailer, product])
    await session.flush()
    listing = TrackedListing(
        canonical_product_id=product.id,
        retailer_id=retailer.id,
        url="https://retailer.test/item",
        pack_qty=Decimal("100"),
        pack_unit="count",
    )
    session.add(listing)
    await session.flush()
    return retailer, product, listing


async def add_observation(
    session,
    product,
    listing,
    retailer,
    *,
    unit_price: str,
    days_ago: float = 0,
    price_type="standard",
    in_stock=True,
    pack_qty="100",
    base_unit_qty="100",
    raw_price=None,
):
    qty = Decimal(base_unit_qty)
    effective = Decimal(unit_price)
    landed = effective * qty
    observation = PriceObservation(
        observed_at=utcnow() - timedelta(days=days_ago),
        canonical_product_id=product.id,
        listing_id=listing.id,
        retailer_id=retailer.id,
        raw_price=Decimal(raw_price) if raw_price is not None else landed,
        pack_qty=Decimal(pack_qty),
        pack_unit="count",
        base_unit_qty=qty,
        shipping_cost=Decimal("0"),
        tax_cost=Decimal("0"),
        landed_price=landed,
        effective_unit_price=effective,
        price_type=price_type,
        in_stock=in_stock,
        source="manual",
        metadata_json={},
    )
    session.add(observation)
    await session.flush()
    return observation


@pytest.mark.asyncio
async def test_stock_up_via_manual_target_with_cold_start(db_session):
    _, product, listing = await seed_product(db_session, target=Decimal("0.25"))
    retailer = await db_session.get(Retailer, listing.retailer_id)
    await add_observation(db_session, product, listing, retailer, unit_price="0.20")

    score = await score_product(db_session, product.id)

    assert score.verdict == "stock_up"
    assert score.observation_count == 1
    assert score.median_90d == Decimal("0.2000")


@pytest.mark.asyncio
async def test_stock_up_via_statistical_threshold(db_session):
    retailer, product, listing = await seed_product(db_session)
    for day in range(1, 11):
        await add_observation(
            db_session, product, listing, retailer, unit_price="0.30", days_ago=day
        )
    await add_observation(
        db_session, product, listing, retailer, unit_price="0.20", price_type="sale"
    )

    score = await score_product(db_session, product.id)

    assert score.verdict == "stock_up"
    assert score.median_90d == Decimal("0.3000")
    assert score.percentile_180d == Decimal("9.09")
    assert score.observation_count == 11
    assert score.percent_below_median_90d == Decimal("33.33")


@pytest.mark.asyncio
async def test_good_buy_at_25th_percentile(db_session):
    retailer, product, listing = await seed_product(db_session)
    for day, price in enumerate(("0.30", "0.31", "0.32"), start=1):
        await add_observation(
            db_session, product, listing, retailer, unit_price=price, days_ago=day
        )
    await add_observation(db_session, product, listing, retailer, unit_price="0.279")

    score = await score_product(db_session, product.id)

    assert score.verdict == "good_buy"
    assert score.percentile_180d == Decimal("25.00")


@pytest.mark.asyncio
async def test_fake_sale_suppressed_when_at_or_above_median(db_session):
    retailer, product, listing = await seed_product(db_session)
    for day, price in enumerate(("0.20", "0.30", "0.40"), start=1):
        await add_observation(
            db_session, product, listing, retailer, unit_price=price, days_ago=day
        )
    await add_observation(
        db_session, product, listing, retailer, unit_price="0.35", price_type="sale"
    )

    score = await score_product(db_session, product.id)

    assert score.verdict == "fake_sale"


@pytest.mark.asyncio
async def test_cold_start_without_target_is_normal(db_session):
    retailer, product, listing = await seed_product(db_session)
    await add_observation(db_session, product, listing, retailer, unit_price="0.30")

    score = await score_product(db_session, product.id)

    assert score.verdict == "normal"
    assert score.best_listing_id == listing.id


@pytest.mark.asyncio
async def test_baseline_pool_excludes_out_of_stock_promo_member_and_bounds(db_session):
    retailer, product, listing = await seed_product(db_session)
    listing.ignore_price_below = Decimal("5.00")
    for day, price in enumerate(("0.10", "0.20", "0.30"), start=1):
        await add_observation(
            db_session, product, listing, retailer, unit_price=price, days_ago=day
        )
    await add_observation(
        db_session, product, listing, retailer, unit_price="0.01", in_stock=False
    )
    await add_observation(
        db_session,
        product,
        listing,
        retailer,
        unit_price="0.01",
        price_type="promo_stacked",
    )
    await add_observation(
        db_session,
        product,
        listing,
        retailer,
        unit_price="0.01",
        price_type="member_only",
    )
    await add_observation(
        db_session, product, listing, retailer, unit_price="0.01", raw_price="1.00"
    )
    await add_observation(
        db_session, product, listing, retailer, unit_price="0.01", days_ago=91
    )

    median = await median_90d(db_session, product.id, utcnow())

    assert median == Decimal("0.2000")


@pytest.mark.asyncio
async def test_member_only_prices_count_when_membership_active(db_session):
    retailer, product, listing = await seed_product(db_session)
    retailer.membership_active = True
    await add_observation(
        db_session, product, listing, retailer, unit_price="0.10", price_type="member_only"
    )
    await add_observation(db_session, product, listing, retailer, unit_price="0.20")
    await add_observation(db_session, product, listing, retailer, unit_price="0.30")

    assert await median_90d(db_session, product.id, utcnow()) == Decimal("0.2000")


async def add_promo(session, retailer, **overrides):
    now = utcnow()
    values = {
        "retailer_id": retailer.id,
        "source": "manual",
        "raw_title": "Promo",
        "discount_type": "percent_off",
        "discount_value": Decimal("25"),
        "scope_type": "sitewide",
        "scope_keywords": [],
        "starts_at": now - timedelta(hours=1),
        "expires_at": now + timedelta(days=1),
    }
    values.update(overrides)
    promo = PromoEvent(**values)
    session.add(promo)
    await session.flush()
    return promo


async def seed_current_listing(db_session):
    retailer, product, listing = await seed_product(
        db_session, category="laundry", brands=["tide"]
    )
    await add_observation(db_session, product, listing, retailer, unit_price="0.20")
    return retailer, product, listing


@pytest.mark.asyncio
async def test_virtual_stacking_percent_off_sitewide(db_session):
    retailer, product, _ = await seed_current_listing(db_session)
    promo = await add_promo(db_session, retailer, promo_code="SAVE25")

    score = await score_product(db_session, product.id)

    assert score.virtual_stacked_unit_price == Decimal("0.1500")
    assert score.applied_promo.id == promo.id
    assert score.applied_promo.promo_code == "SAVE25"


@pytest.mark.asyncio
async def test_virtual_stacking_fixed_off_matching_category(db_session):
    retailer, product, _ = await seed_current_listing(db_session)
    await add_promo(
        db_session,
        retailer,
        discount_type="fixed_off",
        discount_value=Decimal("5.00"),
        scope_type="category",
        scope_keywords=["LAUNDRY"],
    )

    score = await score_product(db_session, product.id)

    assert score.virtual_stacked_unit_price == Decimal("0.1500")


@pytest.mark.asyncio
async def test_virtual_stacking_threshold_min_spend_met_and_unmet(db_session):
    retailer, product, _ = await seed_current_listing(db_session)
    await add_promo(
        db_session,
        retailer,
        raw_title="Unmet threshold",
        discount_type="threshold_off",
        discount_value=Decimal("5.00"),
        min_spend=Decimal("25.00"),
    )

    unmet = await score_product(db_session, product.id)
    assert unmet.virtual_stacked_unit_price is None

    await add_promo(
        db_session,
        retailer,
        raw_title="Met threshold",
        discount_type="threshold_off",
        discount_value=Decimal("5.00"),
        min_spend=Decimal("20.00"),
    )
    met = await score_product(db_session, product.id)
    assert met.virtual_stacked_unit_price == Decimal("0.1500")
    assert met.applied_promo.title == "Met threshold"


@pytest.mark.asyncio
async def test_expired_and_nonmatching_promos_are_ignored(db_session):
    retailer, product, _ = await seed_current_listing(db_session)
    now = utcnow()
    await add_promo(
        db_session,
        retailer,
        raw_title="Expired",
        starts_at=now - timedelta(days=3),
        expires_at=now - timedelta(days=1),
    )
    await add_promo(
        db_session,
        retailer,
        raw_title="Nonmatching",
        scope_type="category",
        scope_keywords=["electronics"],
    )

    score = await score_product(db_session, product.id)

    assert score.virtual_stacked_unit_price is None
    assert score.applied_promo is None


@pytest.mark.asyncio
async def test_shrinkflation_detected_when_latest_base_qty_decreases(db_session):
    retailer, product, listing = await seed_product(db_session)
    await add_observation(
        db_session,
        product,
        listing,
        retailer,
        unit_price="0.20",
        days_ago=1,
        pack_qty="100",
        base_unit_qty="100",
    )
    await add_observation(
        db_session,
        product,
        listing,
        retailer,
        unit_price="0.25",
        pack_qty="80",
        base_unit_qty="80",
    )

    score = await score_product(db_session, product.id)

    assert score.shrinkflation_detected is True


def test_empirical_percentile_exact_decimal_math():
    values = [Decimal("0.30")] * 10 + [Decimal("0.20")]

    assert empirical_percentile(values, Decimal("0.20")) == Decimal("9.09")
    assert empirical_percentile(values, Decimal("0.30")) == Decimal("100.00")


@pytest.mark.asyncio
async def test_latest_out_of_stock_observation_excludes_listing_from_current_best(db_session):
    retailer, product, listing = await seed_product(db_session, target=Decimal("0.25"))
    await add_observation(
        db_session, product, listing, retailer, unit_price="0.20", days_ago=1
    )
    await add_observation(
        db_session, product, listing, retailer, unit_price="0.20", in_stock=False
    )

    score = await score_product(db_session, product.id)

    assert score.best_listing_id is None
    assert score.verdict == "normal"


@pytest.mark.asyncio
async def test_member_only_current_price_requires_active_membership(db_session):
    retailer, product, listing = await seed_product(db_session, target=Decimal("0.25"))
    await add_observation(
        db_session, product, listing, retailer, unit_price="0.20", price_type="member_only"
    )

    unavailable = await score_product(db_session, product.id)
    assert unavailable.best_listing_id is None
    assert unavailable.verdict == "normal"

    retailer.membership_active = True
    await db_session.flush()
    available = await score_product(db_session, product.id)
    assert available.best_listing_id == listing.id
    assert available.verdict == "stock_up"


@pytest.mark.asyncio
async def test_zero_median_does_not_crash_scoring(db_session):
    retailer, product, listing = await seed_product(db_session)
    for days_ago in (2, 1, 0):
        await add_observation(
            db_session, product, listing, retailer, unit_price="0.00", days_ago=days_ago
        )

    score = await score_product(db_session, product.id)

    assert score.verdict == "normal"
    assert score.median_90d == Decimal("0.0000")
    assert score.percent_below_median_90d is None


@pytest.mark.asyncio
async def test_moved_listing_does_not_remain_current_offer_on_old_product(db_session):
    retailer, old_product, listing = await seed_product(db_session)
    await add_observation(db_session, old_product, listing, retailer, unit_price="0.20")
    new_product = CanonicalProduct(name="Paper towels", base_unit="count", category="paper")
    db_session.add(new_product)
    await db_session.flush()
    listing.canonical_product_id = new_product.id
    await db_session.flush()
    await add_observation(db_session, new_product, listing, retailer, unit_price="0.22")

    old_score = await score_product(db_session, old_product.id)
    new_score = await score_product(db_session, new_product.id)

    assert old_score.best_listing_id is None
    assert new_score.best_listing_id == listing.id


@pytest.mark.asyncio
async def test_ignored_promo_does_not_virtual_stack(db_session):
    retailer, product, _ = await seed_current_listing(db_session)
    await add_promo(db_session, retailer, parse_status="ignored")

    score = await score_product(db_session, product.id)

    assert score.virtual_stacked_unit_price is None
    assert score.applied_promo is None
