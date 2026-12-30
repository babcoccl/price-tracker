from collections.abc import AsyncGenerator
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from umbrella.adapters.pricebuddy import PriceBuddyClient
from umbrella.config import Settings, get_settings
from umbrella.db.session import get_session

SettingsDep = Annotated[Settings, Depends(get_settings)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def get_pricebuddy_client(settings: SettingsDep) -> AsyncGenerator[PriceBuddyClient, None]:
    async with PriceBuddyClient(settings.pricebuddy_url, settings.pricebuddy_api_key) as client:
        yield client


PriceBuddyDep = Annotated[PriceBuddyClient, Depends(get_pricebuddy_client)]
