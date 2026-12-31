from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    func,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from umbrella.db.base import Base
from umbrella.services.urls import validate_store_url

StringArray = postgresql.ARRAY(Text()).with_variant(JSON(), "sqlite")
JsonObject = postgresql.JSONB().with_variant(JSON(), "sqlite")
BigIdType = BigInteger().with_variant(Integer(), "sqlite")


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Retailer(TimestampMixin, Base):
    __tablename__ = "retailers"

    id: Mapped[int] = mapped_column(BigIdType, primary_key=True)
    name: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    domain: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    shipping_threshold: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    flat_shipping: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), default=Decimal("0"), server_default="0", nullable=False
    )
    estimated_tax_rate: Mapped[Decimal] = mapped_column(
        Numeric(5, 4), default=Decimal("0"), server_default="0", nullable=False
    )
    membership_active: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    watch_storewide_promos: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true", nullable=False
    )
    sender_domains: Mapped[list[str]] = mapped_column(
        StringArray, default=list, server_default="'{}'", nullable=False
    )
    slickdeals_aliases: Mapped[list[str]] = mapped_column(
        StringArray, default=list, server_default="'{}'", nullable=False
    )

    listings: Mapped[list["TrackedListing"]] = relationship(back_populates="retailer")


class CanonicalProduct(TimestampMixin, Base):
    __tablename__ = "canonical_products"

    id: Mapped[int] = mapped_column(BigIdType, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(
        Text, default="general", server_default="general", nullable=False
    )
    upc_gtin: Mapped[str | None] = mapped_column(Text, index=True)
    base_unit: Mapped[str] = mapped_column(Text, nullable=False)
    target_unit_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    restock_urgency: Mapped[str] = mapped_column(
        Text, default="watch", server_default="watch", nullable=False
    )
    brand_keywords: Mapped[list[str]] = mapped_column(
        StringArray, default=list, server_default="'{}'", nullable=False
    )
    notes: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true", nullable=False
    )

    listings: Mapped[list["TrackedListing"]] = relationship(
        back_populates="canonical_product", cascade="all, delete-orphan"
    )


class TrackedListing(TimestampMixin, Base):
    __tablename__ = "tracked_listings"

    id: Mapped[int] = mapped_column(BigIdType, primary_key=True)
    canonical_product_id: Mapped[int] = mapped_column(
        ForeignKey("canonical_products.id", ondelete="CASCADE"), nullable=False
    )
    retailer_id: Mapped[int] = mapped_column(ForeignKey("retailers.id"), nullable=False)
    url: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    pricebuddy_product_id: Mapped[str | None] = mapped_column(Text, index=True)
    pricebuddy_link_id: Mapped[str | None] = mapped_column(Text)
    pack_qty: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    pack_unit: Mapped[str] = mapped_column(Text, nullable=False)
    ignore_price_below: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    ignore_price_above: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true", nullable=False
    )
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    canonical_product: Mapped[CanonicalProduct] = relationship(back_populates="listings")
    retailer: Mapped[Retailer] = relationship(back_populates="listings")

    @validates("url")
    def validate_url(self, _key: str, value: str) -> str:
        return validate_store_url(value)


class PriceObservation(Base):
    __tablename__ = "price_observations"

    id: Mapped[int] = mapped_column(BigIdType, primary_key=True)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    canonical_product_id: Mapped[int] = mapped_column(
        ForeignKey("canonical_products.id", ondelete="CASCADE"), nullable=False
    )
    listing_id: Mapped[int | None] = mapped_column(
        ForeignKey("tracked_listings.id", ondelete="SET NULL")
    )
    retailer_id: Mapped[int] = mapped_column(ForeignKey("retailers.id"), nullable=False)
    raw_price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    pack_qty: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    pack_unit: Mapped[str] = mapped_column(Text, nullable=False)
    base_unit_qty: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    shipping_cost: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), default=Decimal("0"), server_default="0", nullable=False
    )
    tax_cost: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), default=Decimal("0"), server_default="0", nullable=False
    )
    landed_price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    effective_unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    price_type: Mapped[str] = mapped_column(Text, nullable=False)
    in_stock: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true", nullable=False
    )
    source: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_json: Mapped[dict] = mapped_column(
        JsonObject, default=dict, server_default="'{}'", nullable=False
    )


Index(
    "ix_price_observations_product_observed",
    PriceObservation.canonical_product_id,
    PriceObservation.observed_at.desc(),
)
Index(
    "ix_price_observations_listing_observed",
    PriceObservation.listing_id,
    PriceObservation.observed_at.desc(),
)


class PromoEvent(Base):
    __tablename__ = "promo_events"

    id: Mapped[int] = mapped_column(BigIdType, primary_key=True)
    retailer_id: Mapped[int | None] = mapped_column(ForeignKey("retailers.id"))
    source: Mapped[str] = mapped_column(Text, nullable=False)
    external_ref: Mapped[str | None] = mapped_column(Text, unique=True)
    raw_title: Mapped[str] = mapped_column(Text, nullable=False)
    raw_body: Mapped[str | None] = mapped_column(Text)
    parse_status: Mapped[str] = mapped_column(
        Text, default="pending", server_default="pending", nullable=False
    )
    parse_attempts: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    discount_type: Mapped[str | None] = mapped_column(Text)
    discount_value: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    min_spend: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    scope_type: Mapped[str | None] = mapped_column(Text)
    scope_keywords: Mapped[list[str]] = mapped_column(
        StringArray, default=list, server_default="'{}'", nullable=False
    )
    promo_code: Mapped[str | None] = mapped_column(Text)
    starts_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(3, 2))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ApprovalQueueItem(Base):
    __tablename__ = "approval_queue"

    id: Mapped[int] = mapped_column(BigIdType, primary_key=True)
    item_type: Mapped[str] = mapped_column(Text, nullable=False)
    canonical_product_id: Mapped[int | None] = mapped_column(
        ForeignKey("canonical_products.id", ondelete="CASCADE")
    )
    retailer_id: Mapped[int | None] = mapped_column(ForeignKey("retailers.id"))
    payload_json: Mapped[dict] = mapped_column(JsonObject, nullable=False)
    status: Mapped[str] = mapped_column(
        Text, default="pending", server_default="pending", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class NotificationLog(Base):
    __tablename__ = "notification_log"

    id: Mapped[int] = mapped_column(BigIdType, primary_key=True)
    dedupe_key: Mapped[str] = mapped_column(Text, nullable=False)
    tier: Mapped[str] = mapped_column(Text, nullable=False)
    channel: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_json: Mapped[dict] = mapped_column(
        JsonObject, default=dict, server_default="'{}'", nullable=False
    )
    sent_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


Index("ix_notification_log_dedupe_sent", NotificationLog.dedupe_key, NotificationLog.sent_at.desc())
