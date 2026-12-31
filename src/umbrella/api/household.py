from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from umbrella.api.deps import PriceBuddyDep, SessionDep, SettingsDep, require_api_key
from umbrella.models import ApprovalQueueItem, CanonicalProduct, Retailer
from umbrella.schemas.core import (
    ApprovalOverride,
    ApprovalQueueCreate,
    ApprovalQueueRead,
    ManualObservationCreate,
    ManualObservationRead,
)
from umbrella.services.household import (
    approve_queue_item,
    create_manual_observation,
    get_approval_or_404,
    reject_queue_item,
)

router = APIRouter(prefix="/api", tags=["household"], dependencies=[Depends(require_api_key)])


async def commit_or_409(session) -> None:
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(409, "Resource conflicts with existing catalog data") from exc


def pricebuddy_if_configured(settings, client):
    if not settings.pricebuddy_url or settings.pricebuddy_api_key in {
        "",
        "replace_after_first_boot",
    }:
        return None
    return client


@router.post(
    "/products/{product_id}/observations/manual",
    response_model=ManualObservationRead,
    status_code=status.HTTP_201_CREATED,
)
async def log_manual_observation(
    product_id: int, payload: ManualObservationCreate, session: SessionDep
):
    observation = await create_manual_observation(session, product_id, payload)
    await commit_or_409(session)
    await session.refresh(observation)
    return observation


@router.get("/approvals", response_model=list[ApprovalQueueRead])
async def list_approvals(session: SessionDep, status: str | None = "pending"):
    stmt = select(ApprovalQueueItem).order_by(ApprovalQueueItem.created_at.desc())
    if status and status != "all":
        stmt = stmt.where(ApprovalQueueItem.status == status)
    result = await session.execute(stmt)
    return result.scalars().all()


@router.post("/approvals", response_model=ApprovalQueueRead, status_code=status.HTTP_201_CREATED)
async def create_approval(payload: ApprovalQueueCreate, session: SessionDep):
    if payload.item_type not in {"discovered_listing", "low_confidence_promo"}:
        raise HTTPException(422, "item_type must be discovered_listing or low_confidence_promo")
    if payload.canonical_product_id is not None and await session.get(
        CanonicalProduct, payload.canonical_product_id
    ) is None:
        raise HTTPException(422, "canonical_product_id does not exist")
    if payload.retailer_id is not None and await session.get(Retailer, payload.retailer_id) is None:
        raise HTTPException(422, "retailer_id does not exist")
    item = ApprovalQueueItem(**payload.model_dump())
    session.add(item)
    await commit_or_409(session)
    await session.refresh(item)
    return item


@router.post("/approvals/{approval_id}/approve", response_model=ApprovalQueueRead)
async def approve_approval(
    approval_id: int,
    session: SessionDep,
    client: PriceBuddyDep,
    settings: SettingsDep,
    payload: ApprovalOverride | None = None,
):
    item = await get_approval_or_404(session, approval_id)
    await approve_queue_item(session, item, payload, pricebuddy_if_configured(settings, client))
    await commit_or_409(session)
    await session.refresh(item)
    return item


@router.post("/approvals/{approval_id}/reject", response_model=ApprovalQueueRead)
async def reject_approval(approval_id: int, session: SessionDep):
    item = await get_approval_or_404(session, approval_id)
    await reject_queue_item(session, item)
    await commit_or_409(session)
    await session.refresh(item)
    return item
