from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from statistics import median
from typing import Any

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from umbrella.models import CanonicalProduct, PriceObservation, PromoEvent, Retailer, TrackedListing
from umbrella.schemas.core import AppliedPromo, ObservationPoint, ProductScore
from umbrella.services.pricing import calculate_landed_cost, q4

CENT = Decimal("0.01")
HUNDRED = Decimal("100")


def utcnow() -> datetime:
    return datetime.now(UTC)


def aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def quantize_percent(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def in_bounds(listing: TrackedListing | None, raw_price: Decimal) -> bool:
    if listing is None:
        return True
    if listing.ignore_price_below is not None and raw_price < listing.ignore_price_below:
        return False
    if listing.ignore_price_above is not None and raw_price > listing.ignore_price_above:
        return False
    return True


def baseline_pool_conditions(product_id: int, since: datetime):
    lower_bound = or_(
        TrackedListing.id.is_(None),
        TrackedListing.ignore_price_below.is_(None),
        PriceObservation.raw_price >= TrackedListing.ignore_price_below,
    )
    upper_bound = or_(
        TrackedListing.id.is_(None),
        TrackedListing.ignore_price_above.is_(None),
        PriceObservation.raw_price <= TrackedListing.ignore_price_above,
    )
    allowed_type = or_(
        PriceObservation.price_type.in_(("standard", "sale")),
        and_(
            PriceObservation.price_type == "member_only",
            Retailer.membership_active.is_(True),
        ),
    )
    return [
        PriceObservation.canonical_product_id == product_id,
        PriceObservation.observed_at >= since,
        PriceObservation.in_stock.is_(True),
        allowed_type,
        lower_bound,
        upper_bound,
    ]


def baseline_joins(stmt):
    return stmt.select_from(PriceObservation).join(
        Retailer, PriceObservation.retailer_id == Retailer.id
    ).outerjoin(TrackedListing, PriceObservation.listing_id == TrackedListing.id)


async def baseline_prices(
    session: AsyncSession, product_id: int, days: int, now: datetime
) -> list[Decimal]:
    since = now - timedelta(days=days)
    stmt = baseline_joins(
        select(PriceObservation.effective_unit_price)
    ).where(*baseline_pool_conditions(product_id, since))
    result = await session.execute(stmt)
    return [Decimal(str(value)) for value in result.scalars()]


async def median_90d(session: AsyncSession, product_id: int, now: datetime) -> Decimal | None:
    since = now - timedelta(days=90)
    if session.bind and session.bind.dialect.name == "postgresql":
        median_expression = text(
            "cast(percentile_cont(0.5) within group "
            "(order by price_observations.effective_unit_price) as numeric)"
        )
        stmt = baseline_joins(select(median_expression)).where(
            *baseline_pool_conditions(product_id, since)
        )
        value = await session.scalar(stmt)
        return None if value is None else q4(Decimal(str(value)))

    values = sorted(await baseline_prices(session, product_id, 90, now))
    if not values:
        return None
    return q4(Decimal(str(median(values))))


def empirical_percentile(values: list[Decimal], current: Decimal) -> Decimal | None:
    if not values:
        return None
    at_or_below = sum(1 for value in values if value <= current)
    return quantize_percent(Decimal(at_or_below) * HUNDRED / Decimal(len(values)))


def normalized_keywords(values: list[str]) -> set[str]:
    return {value.strip().lower() for value in values if value and value.strip()}


def promo_matches_product(promo: PromoEvent, product: CanonicalProduct) -> bool:
    if (promo.scope_type or "").strip().lower() == "sitewide":
        return True
    scope = normalized_keywords(promo.scope_keywords or [])
    product_terms = normalized_keywords([product.category, *(product.brand_keywords or [])])
    return bool(scope & product_terms)


async def active_retailer_promos(
    session: AsyncSession, retailer_id: int, now: datetime
) -> list[PromoEvent]:
    result = await session.execute(
        select(PromoEvent)
        .where(
            PromoEvent.retailer_id == retailer_id,
            PromoEvent.parse_status != "ignored",
            func.coalesce(PromoEvent.starts_at, PromoEvent.created_at) <= now,
            PromoEvent.expires_at >= now,
        )
        .order_by(PromoEvent.id)
    )
    return list(result.scalars())


def applied_promo_schema(promo: PromoEvent) -> AppliedPromo:
    return AppliedPromo(
        id=promo.id,
        retailer_id=promo.retailer_id,
        title=promo.raw_title,
        discount_type=promo.discount_type or "other",
        discount_value=promo.discount_value,
        min_spend=promo.min_spend,
        scope_type=promo.scope_type,
        promo_code=promo.promo_code,
        expires_at=promo.expires_at,
    )


def discounted_landed_price(
    raw_price: Decimal, base_unit_qty: Decimal, retailer: Retailer, promo: PromoEvent
) -> Decimal | None:
    if promo.discount_value is None or promo.discount_type not in {
        "percent_off",
        "fixed_off",
        "threshold_off",
    }:
        return None
    if promo.min_spend is not None and raw_price < promo.min_spend:
        return None

    value = Decimal(str(promo.discount_value))
    if promo.discount_type == "percent_off":
        if value < 0 or value > HUNDRED:
            return None
        discounted = raw_price * (HUNDRED - value) / HUNDRED
    else:
        discounted = raw_price - value
    if discounted < 0:
        discounted = Decimal("0")
    return calculate_landed_cost(discounted, base_unit_qty, retailer).effective_unit_price


async def best_virtual_price(
    session: AsyncSession,
    product: CanonicalProduct,
    listing: TrackedListing,
    observation: PriceObservation,
    retailer: Retailer,
    now: datetime,
) -> tuple[Decimal | None, AppliedPromo | None]:
    best_price: Decimal | None = None
    best_promo: AppliedPromo | None = None
    promos = await active_retailer_promos(session, listing.retailer_id, now)
    for promo in promos:
        if not promo_matches_product(promo, product):
            continue
        virtual = discounted_landed_price(
            observation.raw_price, observation.base_unit_qty, retailer, promo
        )
        if virtual is not None and virtual < observation.effective_unit_price:
            if best_price is None or virtual < best_price:
                best_price = virtual
                best_promo = applied_promo_schema(promo)
    return best_price, best_promo


async def latest_listing_rows(
    session: AsyncSession, product_id: int
) -> list[tuple[PriceObservation, TrackedListing, Retailer]]:
    stmt = (
        select(PriceObservation, TrackedListing, Retailer)
        .join(TrackedListing, PriceObservation.listing_id == TrackedListing.id)
        .join(Retailer, TrackedListing.retailer_id == Retailer.id)
        .where(
            PriceObservation.canonical_product_id == product_id,
            TrackedListing.canonical_product_id == product_id,
            TrackedListing.active.is_(True),
        )
        .order_by(
            PriceObservation.listing_id,
            PriceObservation.observed_at.desc(),
            PriceObservation.id.desc(),
        )
    )
    result = await session.execute(stmt)
    latest: dict[int, tuple[PriceObservation, TrackedListing, Retailer]] = {}
    seen_listings: set[int] = set()
    for observation, listing, retailer in result.all():
        if listing.id in seen_listings:
            continue
        seen_listings.add(listing.id)
        member_price_available = (
            observation.price_type != "member_only" or retailer.membership_active
        )
        if (
            observation.in_stock
            and member_price_available
            and in_bounds(listing, observation.raw_price)
        ):
            latest[listing.id] = (observation, listing, retailer)
    return list(latest.values())


async def latest_manual_receipt_rows(
    session: AsyncSession, product_id: int, *, in_stock_only: bool = True
) -> list[tuple[PriceObservation, None, Retailer]]:
    stmt = (
        select(PriceObservation, Retailer)
        .join(Retailer, PriceObservation.retailer_id == Retailer.id)
        .where(
            PriceObservation.canonical_product_id == product_id,
            PriceObservation.listing_id.is_(None),
            PriceObservation.price_type == "manual_receipt",
        )
        .order_by(
            PriceObservation.retailer_id,
            PriceObservation.observed_at.desc(),
            PriceObservation.id.desc(),
        )
    )
    result = await session.execute(stmt)
    latest: dict[int, tuple[PriceObservation, None, Retailer]] = {}
    for observation, retailer in result.all():
        if retailer.id not in latest and (observation.in_stock or not in_stock_only):
            latest[retailer.id] = (observation, None, retailer)
    return list(latest.values())


async def detect_shrinkflation(session: AsyncSession, product_id: int) -> bool:
    stmt = (
        select(PriceObservation)
        .join(TrackedListing, PriceObservation.listing_id == TrackedListing.id)
        .where(
            PriceObservation.canonical_product_id == product_id,
            TrackedListing.canonical_product_id == product_id,
            TrackedListing.active.is_(True),
        )
        .order_by(
            PriceObservation.listing_id,
            PriceObservation.observed_at.desc(),
            PriceObservation.id.desc(),
        )
    )
    result = await session.execute(stmt)
    pairs: dict[int, list[PriceObservation]] = {}
    for observation in result.scalars():
        if observation.listing_id is None:
            continue
        entries = pairs.setdefault(observation.listing_id, [])
        if len(entries) < 2:
            entries.append(observation)
    return any(
        len(entries) == 2 and entries[0].base_unit_qty < entries[1].base_unit_qty
        for entries in pairs.values()
    )


async def observation_history(
    session: AsyncSession, product_id: int, days: int, now: datetime
) -> list[ObservationPoint]:
    result = await session.execute(
        select(PriceObservation)
        .where(
            PriceObservation.canonical_product_id == product_id,
            PriceObservation.observed_at >= now - timedelta(days=days),
        )
        .order_by(PriceObservation.observed_at.desc(), PriceObservation.id.desc())
    )
    return [
        ObservationPoint(
            observed_at=observation.observed_at,
            listing_id=observation.listing_id,
            retailer_id=observation.retailer_id,
            raw_price=observation.raw_price,
            landed_price=observation.landed_price,
            effective_unit_price=observation.effective_unit_price,
            price_type=observation.price_type,
            in_stock=observation.in_stock,
        )
        for observation in result.scalars()
    ]


def verdict_for(
    product: CanonicalProduct,
    current_unit_price: Decimal,
    observed_unit_price: Decimal,
    latest_price_type: str,
    median_value: Decimal | None,
    percentile: Decimal | None,
    count_180d: int,
    count_90d: int,
) -> str:
    if product.target_unit_price is not None and current_unit_price <= product.target_unit_price:
        return "stock_up"
    if (
        median_value is not None
        and percentile is not None
        and count_180d >= 10
        and percentile <= Decimal("10.0")
        and current_unit_price <= median_value * Decimal("0.85")
    ):
        return "stock_up"
    if (
        median_value is not None
        and latest_price_type == "sale"
        and observed_unit_price >= median_value
    ):
        return "fake_sale"
    if median_value is not None and count_90d >= 3:
        percent_below = None
        if median_value > 0:
            percent_below = (median_value - current_unit_price) * HUNDRED / median_value
        if (percentile is not None and percentile <= Decimal("25.0")) or (
            percent_below is not None
            and percent_below >= Decimal("10.0")
            and percent_below < Decimal("15.0")
        ):
            return "good_buy"
    return "normal"


async def score_product(
    session: AsyncSession,
    product_id: int,
    *,
    history_days: int = 90,
    include_history: bool = True,
    include_manual_current: bool = True,
    now: datetime | None = None,
) -> ProductScore | None:
    now = aware(now or utcnow())
    product = await session.get(CanonicalProduct, product_id)
    if product is None:
        return None

    median_value = await median_90d(session, product_id, now)
    prices_180d = await baseline_prices(session, product_id, 180, now)
    prices_90d = await baseline_prices(session, product_id, 90, now)
    current_rows = await latest_listing_rows(session, product_id)
    if include_manual_current:
        current_rows.extend(await latest_manual_receipt_rows(session, product_id))

    best: dict[str, Any] | None = None
    for observation, listing, retailer in current_rows:
        if observation.price_type == "manual_receipt" or listing is None:
            virtual, promo = None, None
        else:
            virtual, promo = await best_virtual_price(
                session, product, listing, observation, retailer, now
            )
        scoring_price = virtual if virtual is not None else observation.effective_unit_price
        candidate = {
            "observation": observation,
            "listing": listing,
            "retailer": retailer,
            "virtual": virtual,
            "promo": promo,
            "scoring_price": scoring_price,
        }
        if best is None or scoring_price < best["scoring_price"]:
            best = candidate

    current_price = best["scoring_price"] if best else None
    percentile = (
        empirical_percentile(prices_180d, current_price) if current_price is not None else None
    )
    percent_below = None
    if median_value is not None and current_price is not None and median_value != 0:
        percent_below = quantize_percent(
            (median_value - current_price) * HUNDRED / median_value
        )

    if best:
        observation = best["observation"]
        verdict = verdict_for(
            product,
            best["scoring_price"],
            observation.effective_unit_price,
            observation.price_type,
            median_value,
            percentile,
            len(prices_180d),
            len(prices_90d),
        )
        shrinkflation = await detect_shrinkflation(session, product_id)
        history = (
            await observation_history(session, product_id, history_days, now)
            if include_history
            else []
        )
        return ProductScore(
            canonical_product_id=product.id,
            product_name=product.name,
            category=product.category,
            restock_urgency=product.restock_urgency,
            best_listing_id=best["listing"].id if best["listing"] is not None else None,
            retailer_id=best["retailer"].id,
            retailer_name=best["retailer"].name,
            landed_price=observation.landed_price,
            effective_unit_price=observation.effective_unit_price,
            virtual_stacked_unit_price=best["virtual"],
            applied_promo=best["promo"],
            median_90d=median_value,
            percentile_180d=percentile,
            observation_count=len(prices_180d),
            verdict=verdict,
            shrinkflation_detected=shrinkflation,
            percent_below_median_90d=percent_below,
            history=history,
        )

    shrinkflation = await detect_shrinkflation(session, product_id)
    history = (
        await observation_history(session, product_id, history_days, now)
        if include_history
        else []
    )
    return ProductScore(
        canonical_product_id=product.id,
        product_name=product.name,
        category=product.category,
        restock_urgency=product.restock_urgency,
        median_90d=median_value,
        percentile_180d=percentile,
        observation_count=len(prices_180d),
        verdict="normal",
        shrinkflation_detected=shrinkflation,
        percent_below_median_90d=percent_below,
        history=history,
    )


async def active_product_ids(session: AsyncSession) -> list[int]:
    result = await session.execute(
        select(CanonicalProduct.id).where(CanonicalProduct.active.is_(True)).order_by(CanonicalProduct.id)
    )
    return list(result.scalars())


async def score_active_products(session: AsyncSession) -> list[ProductScore]:
    scores = []
    for product_id in await active_product_ids(session):
        score = await score_product(session, product_id, include_history=False)
        if score is not None:
            scores.append(score)
    return scores
