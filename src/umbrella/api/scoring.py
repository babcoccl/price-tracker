from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from umbrella.api.deps import NotifierDep, SessionDep, require_api_key
from umbrella.models import PromoEvent, Retailer
from umbrella.schemas.core import (
    DealSummary,
    DigestResult,
    NotificationDelivery,
    ProductScore,
    PromoEventCreate,
    PromoEventRead,
    PromoEventUpdate,
)
from umbrella.services.alerts import (
    VERDICT_PRIORITY,
    score_to_summary,
    send_household_digest,
)
from umbrella.services.scoring import score_active_products, score_product

router = APIRouter(prefix="/api", tags=["deal-scoring"], dependencies=[Depends(require_api_key)])


async def commit_or_409(session) -> None:
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(409, "Promo conflicts with an existing event") from exc


@router.get("/products/{product_id}/score", response_model=ProductScore)
async def get_product_score(product_id: int, session: SessionDep, days: int = 90):
    if days < 1 or days > 730:
        raise HTTPException(422, "days must be between 1 and 730")
    score = await score_product(session, product_id, history_days=days)
    if score is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Product not found")
    return score


@router.get("/deals", response_model=list[DealSummary])
async def list_deals(
    session: SessionDep,
    verdict: str | None = None,
    category: str | None = None,
    restock_urgency: str | None = None,
):
    scores = await score_active_products(session)
    if verdict:
        scores = [score for score in scores if score.verdict == verdict]
    if category:
        scores = [score for score in scores if score.category == category]
    if restock_urgency:
        scores = [score for score in scores if score.restock_urgency == restock_urgency]
    summaries = [score_to_summary(score) for score in scores]
    return sorted(
        summaries,
        key=lambda deal: (
            VERDICT_PRIORITY.get(deal.verdict, 99),
            -(deal.percent_below_median_90d or 0),
            deal.product_name,
        ),
    )


@router.get("/promos", response_model=list[PromoEventRead])
async def list_promos(session: SessionDep):
    result = await session.execute(select(PromoEvent).order_by(PromoEvent.created_at.desc()))
    return result.scalars().all()


@router.get("/promos/{promo_id}", response_model=PromoEventRead)
async def get_promo(promo_id: int, session: SessionDep):
    promo = await session.get(PromoEvent, promo_id)
    if promo is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Promo not found")
    return promo


@router.post("/promos", response_model=PromoEventRead, status_code=status.HTTP_201_CREATED)
async def create_promo(payload: PromoEventCreate, session: SessionDep):
    if payload.retailer_id is not None and await session.get(Retailer, payload.retailer_id) is None:
        raise HTTPException(422, "retailer_id does not exist")
    promo = PromoEvent(**payload.model_dump())
    session.add(promo)
    await commit_or_409(session)
    await session.refresh(promo)
    return promo


@router.patch("/promos/{promo_id}", response_model=PromoEventRead)
async def update_promo(promo_id: int, payload: PromoEventUpdate, session: SessionDep):
    promo = await session.get(PromoEvent, promo_id)
    if promo is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Promo not found")
    data = payload.model_dump(exclude_unset=True)
    retailer_id = data.get("retailer_id", promo.retailer_id)
    if retailer_id is not None and await session.get(Retailer, retailer_id) is None:
        raise HTTPException(422, "retailer_id does not exist")
    for key, value in data.items():
        setattr(promo, key, value)
    await commit_or_409(session)
    await session.refresh(promo)
    return promo


@router.delete("/promos/{promo_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_promo(promo_id: int, session: SessionDep):
    promo = await session.get(PromoEvent, promo_id)
    if promo is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Promo not found")
    await session.delete(promo)
    await commit_or_409(session)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/notifications/test", response_model=NotificationDelivery)
async def send_test_notification(notifier: NotifierDep):
    try:
        sent = await notifier.send(
            "Umbrella test notification",
            "Notification routing is configured correctly.",
            priority="default",
            tags=["white_check_mark"],
        )
    except Exception as exc:
        return NotificationDelivery(sent=False, channel=notifier.channel, detail=str(exc))
    detail = "delivered" if sent else "notifier is not configured; no notification sent"
    return NotificationDelivery(sent=sent, channel=notifier.channel, detail=detail)


@router.post("/notifications/digest", response_model=DigestResult)
async def send_digest_endpoint(
    session: SessionDep,
    notifier: NotifierDep,
    dry_run: bool = True,
):
    return await send_household_digest(session, notifier, dry_run=dry_run)
