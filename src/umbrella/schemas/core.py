from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class RetailerCreate(BaseModel):
    name: str
    domain: str
    shipping_threshold: Decimal | None = None
    flat_shipping: Decimal = Decimal("0")
    estimated_tax_rate: Decimal = Decimal("0")
    membership_active: bool = False
    watch_storewide_promos: bool = True
    sender_domains: list[str] = Field(default_factory=list)
    slickdeals_aliases: list[str] = Field(default_factory=list)


class RetailerUpdate(BaseModel):
    name: str | None = None
    domain: str | None = None
    shipping_threshold: Decimal | None = None
    flat_shipping: Decimal | None = None
    estimated_tax_rate: Decimal | None = None
    membership_active: bool | None = None
    watch_storewide_promos: bool | None = None
    sender_domains: list[str] | None = None
    slickdeals_aliases: list[str] | None = None


class RetailerRead(RetailerCreate):
    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime
    updated_at: datetime


class ProductCreate(BaseModel):
    name: str
    category: str = "general"
    upc_gtin: str | None = None
    base_unit: str
    target_unit_price: Decimal | None = None
    restock_urgency: str = "watch"
    brand_keywords: list[str] = Field(default_factory=list)
    notes: str | None = None
    active: bool = True


class ProductUpdate(BaseModel):
    name: str | None = None
    category: str | None = None
    upc_gtin: str | None = None
    base_unit: str | None = None
    target_unit_price: Decimal | None = None
    restock_urgency: str | None = None
    brand_keywords: list[str] | None = None
    notes: str | None = None
    active: bool | None = None


class ProductRead(ProductCreate):
    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime
    updated_at: datetime


class ListingCreate(BaseModel):
    canonical_product_id: int
    retailer_id: int
    url: str
    pricebuddy_product_id: str | None = None
    pricebuddy_link_id: str | None = None
    pack_qty: Decimal
    pack_unit: str
    ignore_price_below: Decimal | None = None
    ignore_price_above: Decimal | None = None
    active: bool = True


class ListingUpdate(BaseModel):
    canonical_product_id: int | None = None
    retailer_id: int | None = None
    url: str | None = None
    pricebuddy_product_id: str | None = None
    pricebuddy_link_id: str | None = None
    pack_qty: Decimal | None = None
    pack_unit: str | None = None
    ignore_price_below: Decimal | None = None
    ignore_price_above: Decimal | None = None
    active: bool | None = None


class ListingRead(ListingCreate):
    model_config = ConfigDict(from_attributes=True)

    id: int
    last_synced_at: datetime | None
    created_at: datetime
    updated_at: datetime


class SyncStats(BaseModel):
    processed: int
    inserted: int
    skipped: int
    rejected: int
    errors: int


class WebhookResult(SyncStats):
    received: bool
