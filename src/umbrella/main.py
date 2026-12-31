import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from umbrella.adapters.notifier import build_notifier
from umbrella.adapters.pricebuddy import PriceBuddyClient
from umbrella.api.crud import router as crud_router
from umbrella.api.hooks import router as hooks_router
from umbrella.api.household import router as household_router
from umbrella.api.scoring import router as scoring_router
from umbrella.api.system import router as system_router
from umbrella.config import get_settings
from umbrella.db.session import AsyncSessionLocal
from umbrella.logging_config import configure_logging
from umbrella.services.alerts import send_household_digest
from umbrella.services.sync import sync_all_listings
from umbrella.web import BASE_DIR
from umbrella.web import router as web_router

configure_logging()
logger = logging.getLogger(__name__)


async def run_scheduled_pricebuddy_sync() -> None:
    settings = get_settings()
    try:
        async with AsyncSessionLocal() as session:
            async with PriceBuddyClient(
                settings.pricebuddy_url, settings.pricebuddy_api_key
            ) as client:
                stats = await sync_all_listings(
                    session, client, notifier=build_notifier(settings)
                )
        logger.info("PriceBuddy reconciliation completed", extra=stats)
    except Exception:
        logger.exception("PriceBuddy reconciliation failed")


async def run_scheduled_household_digest() -> None:
    settings = get_settings()
    try:
        async with AsyncSessionLocal() as session:
            result = await send_household_digest(session, build_notifier(settings))
        logger.info(
            "Household digest completed",
            extra={"sent": result.sent, "skipped_empty": result.skipped_empty},
        )
    except Exception:
        logger.exception("Household digest failed")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    settings = get_settings()
    scheduler = AsyncIOScheduler(timezone=settings.tz)
    scheduler.add_job(
        run_scheduled_pricebuddy_sync,
        "interval",
        hours=settings.sync_interval_hours,
        id="pricebuddy-reconciliation",
        replace_existing=True,
    )
    scheduler.add_job(
        run_scheduled_household_digest,
        CronTrigger(hour=settings.digest_cron_hour, timezone=settings.tz),
        id="household-deals-digest",
        replace_existing=True,
    )
    scheduler.start()
    app.state.scheduler = scheduler
    yield
    scheduler.shutdown(wait=False)


def create_app() -> FastAPI:
    app = FastAPI(title="Umbrella Price Intelligence", lifespan=lifespan)
    app.include_router(system_router)
    app.include_router(crud_router)
    app.include_router(hooks_router)
    app.include_router(scoring_router)
    app.include_router(household_router)
    app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
    app.include_router(web_router)
    return app


app = create_app()
