from fastapi import APIRouter
from sqlalchemy import text

from umbrella.api.deps import AuthDep, NotifierDep, PriceBuddyDep, SessionDep
from umbrella.schemas.core import SyncStats
from umbrella.services.sync import sync_all_listings

router = APIRouter(tags=["system"])


@router.get("/health")
async def health():
    return {"status": "ok"}


@router.get("/ready")
async def ready(session: SessionDep):
    await session.execute(text("SELECT 1"))
    return {"status": "ready"}


@router.post("/api/sync/pricebuddy", response_model=SyncStats)
async def sync_pricebuddy(
    _auth: AuthDep, session: SessionDep, client: PriceBuddyDep, notifier: NotifierDep
):
    return await sync_all_listings(session, client, notifier=notifier)
