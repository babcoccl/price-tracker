from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from umbrella.adapters.notifier import Notifier
from umbrella.models import NotificationLog, PromoEvent, Retailer
from umbrella.schemas.core import (
    DealSummary,
    DigestPayload,
    DigestResult,
    ProductScore,
    PromoEventRead,
)
from umbrella.services.scoring import aware, score_active_products, score_product, utcnow

VERDICT_PRIORITY = {"stock_up": 0, "good_buy": 1, "normal": 2, "fake_sale": 3}


def current_unit_price(virtual: Decimal | None, effective: Decimal | None) -> Decimal | None:
    return virtual if virtual is not None else effective


def score_to_summary(score: ProductScore) -> DealSummary:
    return DealSummary(
        canonical_product_id=score.canonical_product_id,
        product_name=score.product_name,
        category=score.category,
        restock_urgency=score.restock_urgency,
        retailer_name=score.retailer_name,
        landed_price=score.landed_price,
        effective_unit_price=score.effective_unit_price,
        virtual_stacked_unit_price=score.virtual_stacked_unit_price,
        median_90d=score.median_90d,
        percentile_180d=score.percentile_180d,
        percent_below_median_90d=score.percent_below_median_90d,
        verdict=score.verdict,
        applied_promo=score.applied_promo,
        shrinkflation_detected=score.shrinkflation_detected,
    )


def money(value: Decimal | None) -> str:
    return "n/a" if value is None else f"${value}"


def unit_price(value: Decimal | None) -> str:
    return "n/a" if value is None else f"${value}/unit"


def percent_text(value: Decimal | None) -> str:
    return "n/a" if value is None else f"{value}%"


def instant_alert_content(score: ProductScore) -> tuple[str, str]:
    current = current_unit_price(
        score.virtual_stacked_unit_price, score.effective_unit_price
    )
    title = f"Stock up: {score.product_name}"
    promo = ""
    if score.applied_promo:
        code = f" ({score.applied_promo.promo_code})" if score.applied_promo.promo_code else ""
        promo = f"\nStacked promo: {score.applied_promo.title}{code}"
    body = (
        f"{score.retailer_name}: {money(score.landed_price)} landed, "
        f"{unit_price(current)} effective\n"
        f"{percent_text(score.percent_below_median_90d)} below the 90-day median"
        f"{promo}"
    )
    return title, body


async def record_notification(
    session: AsyncSession,
    *,
    dedupe_key: str,
    tier: str,
    channel: str,
    title: str,
    body: str,
    metadata: dict | None = None,
) -> None:
    session.add(
        NotificationLog(
            dedupe_key=dedupe_key,
            tier=tier,
            channel=channel,
            title=title,
            body=body,
            metadata_json=metadata or {},
        )
    )


async def maybe_send_instant_alert(
    session: AsyncSession,
    notifier: Notifier,
    canonical_product_id: int,
    *,
    now: datetime | None = None,
) -> bool:
    now = aware(now or utcnow())
    score = await score_product(
        session,
        canonical_product_id,
        include_history=False,
        include_manual_current=False,
        now=now,
    )
    if score is None or score.verdict != "stock_up" or score.best_listing_id is None:
        return False

    current = current_unit_price(
        score.virtual_stacked_unit_price, score.effective_unit_price
    )
    if current is None:
        return False
    dedupe_key = f"stock_up:{score.canonical_product_id}:{score.best_listing_id}"
    recent = await session.execute(
        select(NotificationLog)
        .where(
            NotificationLog.dedupe_key == dedupe_key,
            NotificationLog.tier == "instant",
            NotificationLog.sent_at >= now - timedelta(hours=24),
        )
        .order_by(NotificationLog.sent_at.desc(), NotificationLog.id.desc())
        .limit(1)
    )
    last = recent.scalar_one_or_none()
    if last is not None:
        previous_raw = (last.metadata_json or {}).get("effective_unit_price")
        if previous_raw is None:
            return False
        previous = Decimal(str(previous_raw))
        if previous <= 0 or current > previous * Decimal("0.95"):
            return False

    title, body = instant_alert_content(score)
    sent = await notifier.send(
        title,
        body,
        priority="high",
        tags=["shopping_cart", "money_with_wings"],
    )
    if not sent:
        return False
    await record_notification(
        session,
        dedupe_key=dedupe_key,
        tier="instant",
        channel=notifier.channel,
        title=title,
        body=body,
        metadata={"effective_unit_price": str(current)},
    )
    await session.commit()
    return True


async def alert_new_observations(
    session: AsyncSession,
    notifier: Notifier,
    canonical_product_ids: set[int],
) -> int:
    sent = 0
    for product_id in sorted(canonical_product_ids):
        if await maybe_send_instant_alert(session, notifier, product_id):
            sent += 1
    return sent


async def active_sitewide_promos(session: AsyncSession, now: datetime) -> list[PromoEvent]:
    result = await session.execute(
        select(PromoEvent)
        .join(Retailer, PromoEvent.retailer_id == Retailer.id)
        .where(
            Retailer.watch_storewide_promos.is_(True),
            PromoEvent.scope_type == "sitewide",
            PromoEvent.parse_status != "ignored",
            func.coalesce(PromoEvent.starts_at, PromoEvent.created_at) <= now,
            PromoEvent.expires_at >= now,
        )
        .order_by(PromoEvent.expires_at, PromoEvent.id)
    )
    return list(result.scalars())


def sorted_deals(scores: list[ProductScore]) -> list[DealSummary]:
    deals = [
        score_to_summary(score)
        for score in scores
        if score.verdict in {"stock_up", "good_buy"}
    ]
    return sorted(
        deals,
        key=lambda deal: (
            VERDICT_PRIORITY.get(deal.verdict, 99),
            -(deal.percent_below_median_90d or Decimal("-999999")),
            deal.product_name,
        ),
    )


async def build_digest_payload(session: AsyncSession, now: datetime | None = None) -> DigestPayload:
    now = aware(now or utcnow())
    scores = await score_active_products(session)
    promos = await active_sitewide_promos(session, now)
    return DigestPayload(
        generated_at=now,
        deals=sorted_deals(scores),
        sitewide_promos=[PromoEventRead.model_validate(promo) for promo in promos],
    )


def digest_text(payload: DigestPayload) -> tuple[str, str]:
    title = f"Household deals digest: {len(payload.deals)} deals"
    lines = []
    for deal in payload.deals:
        current = current_unit_price(
            deal.virtual_stacked_unit_price, deal.effective_unit_price
        )
        promo = ""
        if deal.applied_promo and deal.applied_promo.promo_code:
            promo = f" · code {deal.applied_promo.promo_code}"
        lines.append(
            f"• {deal.product_name} ({deal.verdict}) — {deal.retailer_name}: "
            f"{money(deal.landed_price)} landed, {unit_price(current)}, "
            f"{percent_text(deal.percent_below_median_90d)} vs 90d median{promo}"
        )
    if payload.sitewide_promos:
        lines.append("")
        lines.append("Active storewide promos:")
        for promo in payload.sitewide_promos:
            code = f" · code {promo.promo_code}" if promo.promo_code else ""
            lines.append(f"• {promo.raw_title}{code}")
    return title, "\n".join(lines)


async def send_household_digest(
    session: AsyncSession,
    notifier: Notifier,
    *,
    dry_run: bool = False,
    now: datetime | None = None,
) -> DigestResult:
    now = aware(now or utcnow())
    payload = await build_digest_payload(session, now)
    if not payload.deals and not payload.sitewide_promos:
        return DigestResult(sent=False, skipped_empty=True, payload=payload)

    title, body = digest_text(payload)
    if dry_run:
        return DigestResult(sent=False, skipped_empty=False, payload=payload)

    sent = await notifier.send(
        title,
        body,
        priority="default",
        tags=["shopping_cart", "calendar"],
    )
    if sent:
        await record_notification(
            session,
            dedupe_key=f"digest:{now.date().isoformat()}",
            tier="digest",
            channel=notifier.channel,
            title=title,
            body=body,
            metadata={
                "deal_count": len(payload.deals),
                "promo_count": len(payload.sitewide_promos),
            },
        )
        await session.commit()
    return DigestResult(sent=sent, skipped_empty=False, payload=payload)
