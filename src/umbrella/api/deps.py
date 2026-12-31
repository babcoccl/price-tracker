import hmac
from collections.abc import AsyncGenerator
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from umbrella.adapters.notifier import Notifier, build_notifier
from umbrella.adapters.pricebuddy import PriceBuddyClient
from umbrella.config import Settings, get_settings
from umbrella.db.session import get_session

SettingsDep = Annotated[Settings, Depends(get_settings)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def get_pricebuddy_client(settings: SettingsDep) -> AsyncGenerator[PriceBuddyClient, None]:
    async with PriceBuddyClient(settings.pricebuddy_url, settings.pricebuddy_api_key) as client:
        yield client


def secrets_equal(supplied: str, expected: str) -> bool:
    try:
        return hmac.compare_digest(supplied, expected)
    except TypeError:
        return False


def bearer_token(request: Request) -> str:
    scheme, _separator, token = request.headers.get("authorization", "").partition(" ")
    return token if scheme.lower() == "bearer" else ""


async def require_api_key(request: Request, settings: SettingsDep) -> None:
    if not secrets_equal(bearer_token(request), settings.umbrella_secret_key):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid API key")


def get_notifier(settings: SettingsDep) -> Notifier:
    return build_notifier(settings)


PriceBuddyDep = Annotated[PriceBuddyClient, Depends(get_pricebuddy_client)]
NotifierDep = Annotated[Notifier, Depends(get_notifier)]
AuthDep = Annotated[None, Depends(require_api_key)]
