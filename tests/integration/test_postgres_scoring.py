import os
import socket
import uuid
from decimal import Decimal

import pytest
from sqlalchemy.engine.url import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.unit.test_scoring import add_observation
from umbrella.db.base import Base
from umbrella.models import CanonicalProduct, Retailer, TrackedListing
from umbrella.services.scoring import median_90d, score_product, utcnow

POSTGRES_DSN = os.environ.get(
    "TEST_POSTGRES_DATABASE_URL",
    "postgresql+asyncpg://dealtracker:testpass@localhost:55432/umbrella",
)


def postgres_available() -> bool:
    url = make_url(POSTGRES_DSN)
    try:
        with socket.create_connection((url.host or "localhost", url.port or 5432), timeout=0.3):
            return True
    except OSError:
        return False


pytestmark = pytest.mark.skipif(
    not postgres_available(), reason="PostgreSQL integration database is not available"
)


@pytest.mark.asyncio
async def test_postgres_percentile_cont_median_and_empirical_percentile():
    engine = create_async_engine(POSTGRES_DSN)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex
    async with factory() as session:
        retailer = Retailer(
            name=f"PG Retailer {suffix}",
            domain=f"{suffix}.test",
            flat_shipping=Decimal("0"),
            estimated_tax_rate=Decimal("0"),
        )
        product = CanonicalProduct(
            name=f"PG Product {suffix}", base_unit="count", category="laundry"
        )
        session.add_all([retailer, product])
        await session.flush()
        listing = TrackedListing(
            canonical_product_id=product.id,
            retailer_id=retailer.id,
            url=f"https://{suffix}.test/item",
            pack_qty=Decimal("100"),
            pack_unit="count",
        )
        session.add(listing)
        await session.flush()
        try:
            for day, unit_price in enumerate(("0.10", "0.20", "0.30", "0.40"), start=1):
                await add_observation(
                    session,
                    product,
                    listing,
                    retailer,
                    unit_price=unit_price,
                    days_ago=day,
                )
            await session.commit()
            now = utcnow()

            # PostgreSQL PERCENTILE_CONT interpolates the even-count baseline to 0.25.
            assert await median_90d(session, product.id, now) == Decimal("0.2500")

            await add_observation(
                session, product, listing, retailer, unit_price="0.15", price_type="sale"
            )
            await session.commit()
            score = await score_product(session, product.id, now=now)

            assert score is not None
            assert score.median_90d == Decimal("0.2000")
            assert score.percentile_180d == Decimal("40.00")
            assert score.observation_count == 5
        finally:
            await session.delete(product)
            await session.delete(retailer)
            await session.commit()
    await engine.dispose()
