from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, model_validator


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


def validate_patch_required_fields(model, required_fields: set[str]):
    invalid = sorted(
        field
        for field in required_fields
        if field in model.model_fields_set and getattr(model, field) is None
    )
    if invalid:
        raise ValueError(f"Required fields cannot be null: {', '.join(invalid)}")
    return model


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

    @model_validator(mode="after")
    def required_fields_not_null(self):
        return validate_patch_required_fields(
            self,
            {
                "name",
                "domain",
                "flat_shipping",
                "estimated_tax_rate",
                "membership_active",
                "watch_storewide_promos",
                "sender_domains",
                "slickdeals_aliases",
            },
        )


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

    @model_validator(mode="after")
    def required_fields_not_null(self):
        return validate_patch_required_fields(
            self,
            {"name", "category", "base_unit", "restock_urgency", "brand_keywords", "active"},
        )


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

    @model_validator(mode="after")
    def required_fields_not_null(self):
        return validate_patch_required_fields(
            self,
            {"canonical_product_id", "retailer_id", "url", "pack_qty", "pack_unit", "active"},
        )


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


class PromoEventCreate(BaseModel):
    retailer_id: int | None = None
    source: str = "manual"
    external_ref: str | None = None
    raw_title: str
    raw_body: str | None = None
    parse_status: str = "parsed"
    discount_type: str | None = None
    discount_value: Decimal | None = None
    min_spend: Decimal | None = None
    scope_type: str | None = None
    scope_keywords: list[str] = Field(default_factory=list)
    promo_code: str | None = None
    starts_at: datetime | None = None
    expires_at: datetime | None = None
    confidence: Decimal | None = None


class PromoEventUpdate(BaseModel):
    retailer_id: int | None = None
    source: str | None = None
    external_ref: str | None = None
    raw_title: str | None = None
    raw_body: str | None = None
    parse_status: str | None = None
    discount_type: str | None = None
    discount_value: Decimal | None = None
    min_spend: Decimal | None = None
    scope_type: str | None = None
    scope_keywords: list[str] | None = None
    promo_code: str | None = None
    starts_at: datetime | None = None
    expires_at: datetime | None = None
    confidence: Decimal | None = None


class PromoEventRead(PromoEventCreate):
    model_config = ConfigDict(from_attributes=True)

    id: int
    parse_attempts: int
    created_at: datetime


class AppliedPromo(BaseModel):
    id: int
    retailer_id: int | None
    title: str
    discount_type: str
    discount_value: Decimal | None
    min_spend: Decimal | None
    scope_type: str | None
    promo_code: str | None = None
    expires_at: datetime | None = None


class ObservationPoint(BaseModel):
    observed_at: datetime
    listing_id: int | None
    retailer_id: int
    raw_price: Decimal
    landed_price: Decimal
    effective_unit_price: Decimal
    price_type: str
    in_stock: bool


class ProductScore(BaseModel):
    canonical_product_id: int
    product_name: str
    category: str
    restock_urgency: str
    best_listing_id: int | None = None
    retailer_id: int | None = None
    retailer_name: str | None = None
    landed_price: Decimal | None = None
    effective_unit_price: Decimal | None = None
    virtual_stacked_unit_price: Decimal | None = None
    applied_promo: AppliedPromo | None = None
    median_90d: Decimal | None = None
    percentile_180d: Decimal | None = None
    observation_count: int
    verdict: str
    shrinkflation_detected: bool
    percent_below_median_90d: Decimal | None = None
    history: list[ObservationPoint] = Field(default_factory=list)


class DealSummary(BaseModel):
    canonical_product_id: int
    product_name: str
    category: str
    restock_urgency: str
    retailer_name: str | None = None
    landed_price: Decimal | None = None
    effective_unit_price: Decimal | None = None
    virtual_stacked_unit_price: Decimal | None = None
    median_90d: Decimal | None = None
    percentile_180d: Decimal | None = None
    percent_below_median_90d: Decimal | None = None
    verdict: str
    applied_promo: AppliedPromo | None = None
    shrinkflation_detected: bool


class ManualObservationCreate(BaseModel):
    retailer_id: int
    raw_price: Decimal = Field(gt=0)
    pack_qty: Decimal = Field(gt=0)
    pack_unit: str
    listing_id: int | None = None
    note: str | None = None
    in_stock: bool = True


class ManualObservationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    observed_at: datetime
    canonical_product_id: int
    listing_id: int | None
    retailer_id: int
    raw_price: Decimal
    pack_qty: Decimal
    pack_unit: str
    base_unit_qty: Decimal
    shipping_cost: Decimal
    tax_cost: Decimal
    landed_price: Decimal
    effective_unit_price: Decimal
    price_type: str
    in_stock: bool
    source: str
    metadata_json: dict


class ApprovalQueueCreate(BaseModel):
    item_type: str
    canonical_product_id: int | None = None
    retailer_id: int | None = None
    payload_json: dict = Field(default_factory=dict)


class ApprovalQueueRead(ApprovalQueueCreate):
    model_config = ConfigDict(from_attributes=True)

    id: int
    status: str
    created_at: datetime
    resolved_at: datetime | None


class ApprovalOverride(BaseModel):
    model_config = ConfigDict(extra="allow")

    canonical_product_id: int | None = None
    retailer_id: int | None = None
    pack_qty: Decimal | None = None
    pack_unit: str | None = None


class NotificationDelivery(BaseModel):
    sent: bool
    channel: str
    detail: str


class DigestPayload(BaseModel):
    generated_at: datetime
    deals: list[DealSummary]
    sitewide_promos: list[PromoEventRead]


class DigestResult(BaseModel):
    sent: bool
    skipped_empty: bool
    payload: DigestPayload
