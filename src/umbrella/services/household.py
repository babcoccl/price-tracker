import logging
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from umbrella.adapters.pricebuddy import PriceBuddyProtocol
from umbrella.models import (
    ApprovalQueueItem,
    CanonicalProduct,
    PriceObservation,
    PromoEvent,
    Retailer,
    TrackedListing,
)
from umbrella.schemas.core import ApprovalOverride, ManualObservationCreate, PromoEventCreate
from umbrella.services.pricing import UnitConversionError, calculate_landed_cost, convert_unit
from umbrella.services.sync import select_price_cache_entry
from umbrella.services.urls import validate_retailer_store_url

logger = logging.getLogger(__name__)


def utcnow() -> datetime:
    return datetime.now(UTC)


def override_data(overrides: ApprovalOverride | None) -> dict[str, Any]:
    if overrides is None:
        return {}
    data = overrides.model_dump(exclude_unset=True)
    data.update(overrides.model_extra or {})
    return {key: value for key, value in data.items() if value is not None}


def parse_datetime_value(value: Any) -> datetime | None:
    if value in (None, "") or isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise HTTPException(422, f"Invalid datetime value: {value}") from exc
    raise HTTPException(422, f"Invalid datetime value: {value}")


def parse_keywords_value(value: Any) -> list[str]:
    if value in (None, ""):
        return []
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    if isinstance(value, list):
        return value
    raise HTTPException(422, "scope_keywords must be a list or comma-separated string")


async def create_manual_observation(
    session: AsyncSession,
    product_id: int,
    payload: ManualObservationCreate,
) -> PriceObservation:
    product = await session.get(CanonicalProduct, product_id)
    if product is None:
        raise HTTPException(404, "Product not found")
    retailer = await session.get(Retailer, payload.retailer_id)
    if retailer is None:
        raise HTTPException(422, "retailer_id does not exist")

    listing = None
    if payload.listing_id is not None:
        listing = await session.get(TrackedListing, payload.listing_id)
        if listing is None or listing.canonical_product_id != product_id:
            raise HTTPException(422, "listing_id does not belong to this product")
        if listing.retailer_id != payload.retailer_id:
            raise HTTPException(422, "retailer_id does not match the selected listing")

    try:
        base_unit_qty = convert_unit(payload.pack_qty, payload.pack_unit, product.base_unit)
    except UnitConversionError as exc:
        raise HTTPException(422, str(exc)) from exc
    raw_price = payload.raw_price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    cost = calculate_landed_cost(raw_price, base_unit_qty, retailer)
    observation = PriceObservation(
        canonical_product_id=product.id,
        listing_id=listing.id if listing else None,
        retailer_id=retailer.id,
        raw_price=raw_price,
        pack_qty=payload.pack_qty,
        pack_unit=payload.pack_unit.strip().lower(),
        base_unit_qty=base_unit_qty,
        shipping_cost=cost.shipping_cost,
        tax_cost=cost.tax_cost,
        landed_price=cost.landed_price,
        effective_unit_price=cost.effective_unit_price,
        price_type="manual_receipt",
        in_stock=payload.in_stock,
        source="manual",
        metadata_json={"note": payload.note} if payload.note else {},
    )
    session.add(observation)
    await session.flush()
    return observation


async def get_approval_or_404(session: AsyncSession, approval_id: int) -> ApprovalQueueItem:
    result = await session.execute(
        select(ApprovalQueueItem).where(ApprovalQueueItem.id == approval_id).with_for_update()
    )
    item = result.scalar_one_or_none()
    if item is None:
        raise HTTPException(404, "Approval item not found")
    return item


async def register_listing_in_pricebuddy(
    client: PriceBuddyProtocol | None,
    listing: TrackedListing,
    product: CanonicalProduct,
) -> None:
    if client is None:
        return
    try:
        pricebuddy_product = await client.create_product_or_link(product.name, listing.url)
        listing.pricebuddy_product_id = pricebuddy_product.id
        entry = select_price_cache_entry(pricebuddy_product, listing)
        listing.pricebuddy_link_id = entry.url_id if entry else None
    except Exception:
        logger.exception("PriceBuddy registration failed for approved listing %s", listing.id)


async def approve_discovered_listing(
    session: AsyncSession,
    item: ApprovalQueueItem,
    overrides: dict[str, Any],
    client: PriceBuddyProtocol | None,
) -> TrackedListing:
    payload = {**item.payload_json, **overrides}
    product_id = payload.get("canonical_product_id") or item.canonical_product_id
    retailer_id = payload.get("retailer_id") or item.retailer_id
    url = payload.get("url")
    pack_qty = (
        payload.get("pack_qty")
        or payload.get("inferred_pack_qty")
        or payload.get("pack_size_qty")
    )
    pack_unit = (
        payload.get("pack_unit")
        or payload.get("inferred_pack_unit")
        or payload.get("pack_size_unit")
    )
    missing = [
        name
        for name, value in {
            "canonical_product_id": product_id,
            "retailer_id": retailer_id,
            "url": url,
            "pack_qty": pack_qty,
            "pack_unit": pack_unit,
        }.items()
        if value in (None, "")
    ]
    if missing:
        raise HTTPException(422, f"Missing required listing fields: {', '.join(missing)}")

    product = await session.get(CanonicalProduct, int(product_id))
    if product is None:
        raise HTTPException(422, "canonical_product_id does not exist")
    retailer = await session.get(Retailer, int(retailer_id))
    if retailer is None:
        raise HTTPException(422, "retailer_id does not exist")
    try:
        validate_retailer_store_url(str(url), retailer.domain)
        qty = Decimal(str(pack_qty))
        if qty <= 0:
            raise ValueError
        convert_unit(qty, str(pack_unit), product.base_unit)
    except (ValueError, UnitConversionError) as exc:
        raise HTTPException(422, f"Invalid pack size: {exc}") from exc

    listing = TrackedListing(
        canonical_product_id=product.id,
        retailer_id=int(retailer_id),
        url=str(url),
        pack_qty=qty,
        pack_unit=str(pack_unit).strip().lower(),
        pricebuddy_product_id=payload.get("pricebuddy_product_id"),
        pricebuddy_link_id=payload.get("pricebuddy_link_id"),
        active=True,
    )
    session.add(listing)
    await session.flush()
    if listing.pricebuddy_product_id is None:
        await register_listing_in_pricebuddy(client, listing, product)
    return listing


async def approve_low_confidence_promo(
    session: AsyncSession,
    item: ApprovalQueueItem,
    overrides: dict[str, Any],
) -> PromoEvent:
    payload = {**item.payload_json, **overrides}
    system_fields = {"id", "parse_status", "parse_attempts", "created_at"} & payload.keys()
    if system_fields:
        fields = ", ".join(sorted(system_fields))
        raise HTTPException(422, f"Promo approval cannot set system fields: {fields}")
    if not payload.get("raw_title"):
        raise HTTPException(422, "Missing required promo field: raw_title")
    retailer_id = payload.get("retailer_id") or item.retailer_id
    if retailer_id is not None and await session.get(Retailer, int(retailer_id)) is None:
        raise HTTPException(422, "retailer_id does not exist")
    try:
        validated = PromoEventCreate(
            retailer_id=int(retailer_id) if retailer_id is not None else None,
            source=payload.get("source") or "manual",
            external_ref=payload.get("external_ref"),
            raw_title=str(payload["raw_title"]),
            raw_body=payload.get("raw_body"),
            parse_status="parsed",
            discount_type=payload.get("discount_type"),
            discount_value=payload.get("discount_value"),
            min_spend=payload.get("min_spend"),
            scope_type=payload.get("scope_type"),
            scope_keywords=parse_keywords_value(payload.get("scope_keywords")),
            promo_code=payload.get("promo_code"),
            starts_at=parse_datetime_value(payload.get("starts_at")),
            expires_at=parse_datetime_value(payload.get("expires_at")),
            confidence=payload.get("confidence"),
        )
    except ValidationError as exc:
        raise HTTPException(422, "Invalid promo approval payload") from exc
    for field in ("discount_value", "min_spend"):
        value = getattr(validated, field)
        if value is not None and value < 0:
            raise HTTPException(422, f"{field} must not be negative")
    confidence = validated.confidence
    if confidence is not None and not Decimal("0") <= confidence <= Decimal("1"):
        raise HTTPException(422, "confidence must be between 0 and 1")
    promo = PromoEvent(**validated.model_dump())
    session.add(promo)
    await session.flush()
    return promo


async def approve_queue_item(
    session: AsyncSession,
    item: ApprovalQueueItem,
    overrides: ApprovalOverride | None,
    client: PriceBuddyProtocol | None = None,
) -> ApprovalQueueItem:
    if item.status != "pending":
        raise HTTPException(409, "Approval item has already been resolved")
    data = override_data(overrides)
    if item.item_type == "discovered_listing":
        await approve_discovered_listing(session, item, data, client)
    elif item.item_type == "low_confidence_promo":
        await approve_low_confidence_promo(session, item, data)
    else:
        raise HTTPException(422, f"Unsupported approval item_type: {item.item_type}")
    item.status = "approved"
    item.resolved_at = utcnow()
    await session.flush()
    return item


async def reject_queue_item(session: AsyncSession, item: ApprovalQueueItem) -> ApprovalQueueItem:
    if item.status != "pending":
        raise HTTPException(409, "Approval item has already been resolved")
    item.status = "rejected"
    item.resolved_at = utcnow()
    await session.flush()
    return item
