# ruff: noqa: E402
import json
import os
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault("POSTGRES_PASSWORD", "test-postgres-password")
os.environ.setdefault("UMBRELLA_SECRET_KEY", "test-api-secret")
os.environ.setdefault("WEBHOOK_SECRET", "test-secret")
os.environ.setdefault("HOUSEHOLD_PASSCODE", "test-household-passcode")

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from umbrella.adapters.pricebuddy import parse_product
from umbrella.api.deps import get_pricebuddy_client
from umbrella.config import Settings, get_settings
from umbrella.db.base import Base
from umbrella.db.session import get_session
from umbrella.main import app
from umbrella.models import CanonicalProduct, Retailer, TrackedListing

FIXTURES = Path(__file__).parent / "fixtures" / "pricebuddy"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


class FakePriceBuddyClient:
    def __init__(self) -> None:
        self.payload = load_fixture("product_detail.json")
        self.requests = []

    async def list_products(self):
        return [parse_product(self.payload)]

    async def get_product(self, product_id, include_insights=True):
        self.requests.append((str(product_id), include_insights))
        return parse_product(self.payload)

    async def create_product_or_link(self, title, url, product_id=None, **fields):
        return parse_product(self.payload)

    async def preview_meta_extraction(self, url):
        return load_fixture("meta_extraction.json")["data"]


@pytest.fixture
async def session_factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/test.db")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


@pytest.fixture
async def db_session(session_factory):
    async with session_factory() as session:
        yield session


@pytest.fixture
def fake_pricebuddy():
    return FakePriceBuddyClient()


@pytest.fixture
async def client(session_factory, fake_pricebuddy):
    async def override_session():
        async with session_factory() as session:
            yield session

    settings = Settings(
        database_url="sqlite+aiosqlite:///:memory:",
        postgres_password="test-postgres-password",
        umbrella_secret_key="test-api-secret",
        webhook_secret="test-secret",
        household_passcode="test-household-passcode",
        pricebuddy_url="http://pricebuddy.test",
        pricebuddy_api_key="token",
    )
    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_pricebuddy_client] = lambda: fake_pricebuddy
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": "Bearer test-api-secret"},
    ) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
async def seeded_listing(session_factory):
    async with session_factory() as session:
        retailer = Retailer(
            name="Target",
            domain="target.com",
            shipping_threshold=Decimal("35.00"),
            flat_shipping=Decimal("5.00"),
            estimated_tax_rate=Decimal("0.0550"),
        )
        product = CanonicalProduct(name="Detergent pods", base_unit="count")
        session.add_all([retailer, product])
        await session.flush()
        listing = TrackedListing(
            canonical_product_id=product.id,
            retailer_id=retailer.id,
            url="https://www.target.com/p/detergent-pods/-/A-12345678",
            pricebuddy_product_id="42",
            pricebuddy_link_id="7",
            pack_qty=Decimal("84"),
            pack_unit="count",
        )
        session.add(listing)
        await session.commit()
        return {
            "retailer_id": retailer.id,
            "product_id": product.id,
            "listing_id": listing.id,
        }
