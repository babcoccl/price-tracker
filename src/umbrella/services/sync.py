from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from umbrella.adapters.pricebuddy import (
    PriceBuddyProduct,
    PriceBuddyProtocol,
    PriceCacheEntry,
)
from umbrella.models import PriceObservation, TrackedListing
from umbrella.services.pricing import UnitConversionError, calculate_landed_cost, convert_unit
from umbrella.services.urls import validate_retailer_store_url

if TYPE_CHECKING:
    from umbrella.adapters.notifier import Notifier

logger = logging.getLogger(__name__)
ObservationStatus = Literal["inserted", "skipped", "rejected"]


def utcnow() -> datetime:
    return datetime.now(UTC)


def aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def listings_query() -> Select[tuple[TrackedListing]]:
    return select(TrackedListing).options(
        selectinload(TrackedListing.canonical_product), selectinload(TrackedListing.retailer)
    )


def select_price_cache_entry(
    product: PriceBuddyProduct, listing: TrackedListing
) -> PriceCacheEntry | None:
    if not product.price_cache:
        return None
    if listing.pricebuddy_link_id:
        for entry in product.price_cache:
            if entry.url_id == str(listing.pricebuddy_link_id):
                return entry
    for entry in product.price_cache:
        if entry.url == listing.url:
            return entry
    return None


def within_sanity_bounds(listing: TrackedListing, price: Decimal) -> bool:
    if listing.ignore_price_below is not None and price < listing.ignore_price_below:
        return False
    if listing.ignore_price_above is not None and price > listing.ignore_price_above:
        return False
    return True


async def latest_observation(session: AsyncSession, listing_id: int) -> PriceObservation | None:
    result = await session.execute(
        select(PriceObservation)
        .where(PriceObservation.listing_id == listing_id)
        .order_by(PriceObservation.observed_at.desc(), PriceObservation.id.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


def duplicate_or_fresh(
    latest: PriceObservation, listing: TrackedListing, entry: PriceCacheEntry, now: datetime
) -> bool:
    same_state = (
        latest.raw_price == entry.price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        and latest.in_stock == entry.in_stock
        and latest.price_type == entry.price_type
        and latest.pack_qty == listing.pack_qty
        and latest.pack_unit == listing.pack_unit
    )
    return same_state and aware(latest.observed_at) > now - timedelta(hours=24)


async def insert_listing_observation(
    session: AsyncSession,
    listing: TrackedListing,
    entry: PriceCacheEntry,
    source: str,
    metadata: dict[str, Any] | None = None,
    dedupe: bool = False,
) -> tuple[PriceObservation | None, ObservationStatus]:
    raw_price = entry.price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if not within_sanity_bounds(listing, raw_price):
        logger.warning(
            "Rejected PriceBuddy price outside sanity bounds",
            extra={"listing_id": listing.id, "price": str(raw_price)},
        )
        return None, "rejected"

    if dedupe and (latest := await latest_observation(session, listing.id)):
        if duplicate_or_fresh(latest, listing, entry, utcnow()):
            return None, "skipped"

    product = listing.canonical_product
    base_unit_qty = convert_unit(listing.pack_qty, listing.pack_unit, product.base_unit)
    cost = calculate_landed_cost(raw_price, base_unit_qty, listing.retailer)
    observation = PriceObservation(
        canonical_product_id=listing.canonical_product_id,
        listing_id=listing.id,
        retailer_id=listing.retailer_id,
        raw_price=raw_price,
        pack_qty=listing.pack_qty,
        pack_unit=listing.pack_unit,
        base_unit_qty=base_unit_qty,
        shipping_cost=cost.shipping_cost,
        tax_cost=cost.tax_cost,
        landed_price=cost.landed_price,
        effective_unit_price=cost.effective_unit_price,
        price_type=entry.price_type,
        in_stock=entry.in_stock,
        source=source,
        metadata_json=metadata or {},
    )
    session.add(observation)
    return observation, "inserted"


async def ingest_pricebuddy_product(
    session: AsyncSession,
    client_product: PriceBuddyProduct,
    listing: TrackedListing,
    source: str,
    dedupe: bool,
) -> ObservationStatus:
    entry = select_price_cache_entry(client_product, listing)
    if entry is None:
        logger.warning("PriceBuddy product %s has no usable price cache", client_product.id)
        return "rejected"
    metadata = {
        "pricebuddy_product_id": client_product.id,
        "price_cache_entry": entry.raw,
        "insights": client_product.raw.get("insights"),
    }
    try:
        _observation, status = await insert_listing_observation(
            session, listing, entry, source, metadata=metadata, dedupe=dedupe
        )
    except (UnitConversionError, ValueError):
        logger.exception("Cannot normalize units for listing %s", listing.id)
        return "rejected"
    return status


async def link_unmapped_listings(session: AsyncSession, client: PriceBuddyProtocol) -> int:
    result = await session.execute(
        listings_query().where(
            TrackedListing.active.is_(True), TrackedListing.pricebuddy_product_id.is_(None)
        )
    )
    unmapped = list(result.scalars())
    if not unmapped:
        return 0

    products = await client.list_products()
    entries_by_url = {
        entry.url: (product, entry)
        for product in products
        for entry in product.price_cache
        if entry.url
    }
    linked = 0
    for listing in unmapped:
        match = entries_by_url.get(listing.url)
        if match is not None:
            product, entry = match
            listing.pricebuddy_product_id = product.id
            listing.pricebuddy_link_id = entry.url_id
            linked += 1
            continue
        try:
            validate_retailer_store_url(listing.url, listing.retailer.domain)
        except ValueError:
            logger.warning("Skipping unsafe or mismatched listing URL %s", listing.id)
            continue
        try:
            created = await client.create_product_or_link(
                listing.canonical_product.name, listing.url
            )
        except Exception:
            logger.exception("PriceBuddy product creation failed for listing %s", listing.id)
            continue
        listing.pricebuddy_product_id = created.id
        created_entry = select_price_cache_entry(created, listing)
        listing.pricebuddy_link_id = created_entry.url_id if created_entry else None
        linked += 1
    return linked


async def sync_all_listings(
    session: AsyncSession,
    client: PriceBuddyProtocol,
    listing_ids: list[int] | None = None,
    notifier: Notifier | None = None,
) -> dict[str, int]:
    stats = {"processed": 0, "inserted": 0, "skipped": 0, "rejected": 0, "errors": 0}
    inserted_product_ids: set[int] = set()
    try:
        linked = await link_unmapped_listings(session, client)
        if linked:
            logger.info("Linked %s Umbrella listings to PriceBuddy products", linked)
    except Exception:
        logger.exception("PriceBuddy product catalog fetch failed")
        stats["errors"] += 1

    query = listings_query().where(
        TrackedListing.active.is_(True), TrackedListing.pricebuddy_product_id.is_not(None)
    )
    if listing_ids is not None:
        query = query.where(TrackedListing.id.in_(listing_ids))
    result = await session.execute(query.order_by(TrackedListing.id))
    listings = list(result.scalars())

    for listing in listings:
        stats["processed"] += 1
        try:
            product = await client.get_product(listing.pricebuddy_product_id, include_insights=True)
        except Exception:
            logger.exception("PriceBuddy fetch failed for listing %s", listing.id)
            stats["errors"] += 1
            continue
        status = await ingest_pricebuddy_product(
            session, product, listing, source="pricebuddy_sync", dedupe=True
        )
        stats[status] += 1
        if status == "inserted":
            inserted_product_ids.add(listing.canonical_product_id)
        listing.last_synced_at = utcnow()

    await session.commit()
    if notifier is not None and inserted_product_ids:
        from umbrella.services.alerts import alert_new_observations

        try:
            await alert_new_observations(session, notifier, inserted_product_ids)
        except Exception:
            logger.exception("Instant deal notification evaluation failed")
            stats["errors"] += 1
    return stats
