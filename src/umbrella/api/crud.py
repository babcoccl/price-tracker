from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from umbrella.api.deps import SessionDep, require_api_key
from umbrella.models import CanonicalProduct, PriceObservation, Retailer, TrackedListing
from umbrella.schemas.core import (
    ListingCreate,
    ListingRead,
    ListingUpdate,
    ProductCreate,
    ProductRead,
    ProductUpdate,
    RetailerCreate,
    RetailerRead,
    RetailerUpdate,
)
from umbrella.services.pricing import UnitConversionError, convert_unit, dimension_for_unit
from umbrella.services.urls import validate_retailer_store_url, validate_store_url

router = APIRouter(prefix="/api", tags=["core"], dependencies=[Depends(require_api_key)])
BASE_UNITS = {"oz", "lb", "g", "fl_oz", "ml", "count", "sheet"}


def validate_base_unit(unit: str) -> None:
    normalized = unit.strip().lower()
    if normalized not in BASE_UNITS:
        raise HTTPException(422, "Unsupported base_unit")
    try:
        dimension_for_unit(normalized)
    except UnitConversionError as exc:
        raise HTTPException(422, str(exc)) from exc


def validate_url_or_422(url: str) -> None:
    try:
        validate_store_url(url)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


async def commit_or_409(session) -> None:
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(409, "Resource conflicts with existing catalog data") from exc


async def get_or_404(session, model, object_id: int):
    obj = await session.get(model, object_id)
    if obj is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    return obj


async def validate_listing(
    session,
    canonical_product_id: int,
    retailer_id: int,
    pack_qty,
    pack_unit: str,
    ignore_price_below=None,
    ignore_price_above=None,
    url: str | None = None,
) -> None:
    product = await session.get(CanonicalProduct, canonical_product_id)
    if product is None:
        raise HTTPException(422, "canonical_product_id does not exist")
    retailer = await session.get(Retailer, retailer_id)
    if retailer is None:
        raise HTTPException(422, "retailer_id does not exist")
    if url is not None:
        try:
            validate_retailer_store_url(url, retailer.domain)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    if pack_qty <= 0:
        raise HTTPException(422, "pack_qty must be greater than zero")
    try:
        convert_unit(pack_qty, pack_unit, product.base_unit)
    except UnitConversionError as exc:
        raise HTTPException(422, str(exc)) from exc
    if (
        ignore_price_below is not None
        and ignore_price_above is not None
        and ignore_price_below >= ignore_price_above
    ):
        raise HTTPException(
            422,
            "ignore_price_below must be less than ignore_price_above",
        )


@router.get("/retailers", response_model=list[RetailerRead])
async def list_retailers(session: SessionDep):
    result = await session.execute(select(Retailer).order_by(Retailer.name))
    return result.scalars().all()


@router.post("/retailers", response_model=RetailerRead, status_code=status.HTTP_201_CREATED)
async def create_retailer(payload: RetailerCreate, session: SessionDep):
    retailer = Retailer(**payload.model_dump())
    session.add(retailer)
    await commit_or_409(session)
    await session.refresh(retailer)
    return retailer


@router.get("/retailers/{retailer_id}", response_model=RetailerRead)
async def get_retailer(retailer_id: int, session: SessionDep):
    return await get_or_404(session, Retailer, retailer_id)


@router.patch("/retailers/{retailer_id}", response_model=RetailerRead)
async def update_retailer(retailer_id: int, payload: RetailerUpdate, session: SessionDep):
    retailer = await get_or_404(session, Retailer, retailer_id)
    for key, value in payload.model_dump(exclude_unset=True).items():
        setattr(retailer, key, value)
    await commit_or_409(session)
    await session.refresh(retailer)
    return retailer


@router.delete("/retailers/{retailer_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_retailer(retailer_id: int, session: SessionDep):
    retailer = await get_or_404(session, Retailer, retailer_id)
    await session.delete(retailer)
    await commit_or_409(session)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/products", response_model=list[ProductRead])
async def list_products(session: SessionDep):
    result = await session.execute(select(CanonicalProduct).order_by(CanonicalProduct.name))
    return result.scalars().all()


@router.post("/products", response_model=ProductRead, status_code=status.HTTP_201_CREATED)
async def create_product(payload: ProductCreate, session: SessionDep):
    validate_base_unit(payload.base_unit)
    product = CanonicalProduct(**payload.model_dump())
    session.add(product)
    await commit_or_409(session)
    await session.refresh(product)
    return product


@router.get("/products/{product_id}", response_model=ProductRead)
async def get_product(product_id: int, session: SessionDep):
    return await get_or_404(session, CanonicalProduct, product_id)


@router.patch("/products/{product_id}", response_model=ProductRead)
async def update_product(product_id: int, payload: ProductUpdate, session: SessionDep):
    product = await get_or_404(session, CanonicalProduct, product_id)
    data = payload.model_dump(exclude_unset=True)
    if "base_unit" in data:
        validate_base_unit(data["base_unit"])
        if data["base_unit"] != product.base_unit:
            listing_count = await session.scalar(
                select(func.count(TrackedListing.id)).where(
                    TrackedListing.canonical_product_id == product.id
                )
            )
            observation_count = await session.scalar(
                select(func.count(PriceObservation.id)).where(
                    PriceObservation.canonical_product_id == product.id
                )
            )
            if listing_count or observation_count:
                raise HTTPException(
                    409,
                    "base_unit cannot change after listings or price observations exist",
                )
    for key, value in data.items():
        setattr(product, key, value)
    await commit_or_409(session)
    await session.refresh(product)
    return product


@router.delete("/products/{product_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_product(product_id: int, session: SessionDep):
    product = await get_or_404(session, CanonicalProduct, product_id)
    await session.delete(product)
    await commit_or_409(session)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/listings", response_model=list[ListingRead])
async def list_listings(session: SessionDep):
    result = await session.execute(select(TrackedListing).order_by(TrackedListing.id))
    return result.scalars().all()


@router.post("/listings", response_model=ListingRead, status_code=status.HTTP_201_CREATED)
async def create_listing(payload: ListingCreate, session: SessionDep):
    validate_url_or_422(payload.url)
    await validate_listing(
        session,
        payload.canonical_product_id,
        payload.retailer_id,
        payload.pack_qty,
        payload.pack_unit,
        payload.ignore_price_below,
        payload.ignore_price_above,
        payload.url,
    )
    listing = TrackedListing(**payload.model_dump())
    session.add(listing)
    await commit_or_409(session)
    await session.refresh(listing)
    return listing


@router.get("/listings/{listing_id}", response_model=ListingRead)
async def get_listing(listing_id: int, session: SessionDep):
    return await get_or_404(session, TrackedListing, listing_id)


@router.patch("/listings/{listing_id}", response_model=ListingRead)
async def update_listing(listing_id: int, payload: ListingUpdate, session: SessionDep):
    listing = await get_or_404(session, TrackedListing, listing_id)
    data = payload.model_dump(exclude_unset=True)
    validation_keys = {
        "canonical_product_id",
        "retailer_id",
        "pack_qty",
        "pack_unit",
        "ignore_price_below",
        "ignore_price_above",
    }
    merged = {
        "canonical_product_id": listing.canonical_product_id,
        "retailer_id": listing.retailer_id,
        "pack_qty": listing.pack_qty,
        "pack_unit": listing.pack_unit,
        "ignore_price_below": listing.ignore_price_below,
        "ignore_price_above": listing.ignore_price_above,
        **{key: value for key, value in data.items() if key in validation_keys},
    }
    if "url" in data or "retailer_id" in data:
        merged["url"] = data.get("url", listing.url)
    await validate_listing(session, **merged)
    if "url" in data:
        validate_url_or_422(data["url"])
    url_changed = "url" in data and data["url"] != listing.url
    for key, value in data.items():
        setattr(listing, key, value)
    if url_changed:
        if "pricebuddy_product_id" not in data:
            listing.pricebuddy_product_id = None
        if "pricebuddy_link_id" not in data:
            listing.pricebuddy_link_id = None
    await commit_or_409(session)
    await session.refresh(listing)
    return listing


@router.delete("/listings/{listing_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_listing(listing_id: int, session: SessionDep):
    listing = await get_or_404(session, TrackedListing, listing_id)
    await session.delete(listing)
    await commit_or_409(session)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
