import logging
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

import httpx

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PriceCacheEntry:
    url_id: str | None
    url: str | None
    price: Decimal
    in_stock: bool
    price_type: str = "standard"
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PriceBuddyProduct:
    id: str
    title: str | None
    price_cache: list[PriceCacheEntry]
    raw: dict[str, Any]


class PriceBuddyProtocol(Protocol):
    async def list_products(self) -> list[PriceBuddyProduct]: ...

    async def get_product(
        self, product_id: str | int, include_insights: bool = True
    ) -> PriceBuddyProduct: ...

    async def create_product_or_link(
        self,
        title: str,
        url: str,
        product_id: str | int | None = None,
        **fields: Any,
    ) -> PriceBuddyProduct: ...

    async def preview_meta_extraction(self, url: str) -> dict[str, Any]: ...


PRODUCT_KEYS = {
    "id",
    "title",
    "title_short",
    "primary_image",
    "image",
    "notes",
    "action_urls",
    "view_url",
    "price_cache",
    "prices",
    "listings",
    "average_price",
    "trend",
    "urls_array",
    "ignored_urls",
    "ignored_search_urls",
    "current_price",
    "is_last_scrape_successful",
    "is_notified_price",
    "unit_of_measure",
    "created_at",
    "updated_at",
    "status",
    "favourite",
    "notify_price",
    "notify_percent",
    "notify_in_stock",
    "notify_on_change",
    "next_check_at",
    "refresh_interval",
    "paused",
    "user_id",
    "price_aggregates",
    "insights",
    "ignore_price_below",
    "ignore_price_above",
    "tags",
    "user",
}
PRICE_CACHE_KEYS = {
    "store_id",
    "store_name",
    "url_id",
    "id",
    "link_id",
    "url",
    "buy_url",
    "product_url",
    "trend",
    "price",
    "current_price",
    "unit_price",
    "price_factor",
    "history",
    "last_scrape",
    "last_checked",
    "check_failed",
    "check_reason",
    "locale",
    "currency",
    "unit_of_measure",
    "availability",
    "stock_status",
    "in_stock",
    "variant",
    "price_breakdown",
    "original_price",
    "original_unit_price",
    "original_locale",
    "original_currency",
    "exchange_rate",
    "is_current",
    "sale",
    "price_type",
}


def warn_unexpected(payload: dict[str, Any], expected: set[str], context: str) -> None:
    unexpected = sorted(set(payload) - expected)
    if unexpected:
        logger.warning("Unexpected PriceBuddy %s fields ignored: %s", context, ",".join(unexpected))


def unwrap_data(payload: dict[str, Any]) -> Any:
    return payload.get("data", payload) if isinstance(payload, dict) else payload


def parse_decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def parse_stock(entry: dict[str, Any]) -> bool:
    if isinstance(entry.get("in_stock"), bool):
        return entry["in_stock"]
    availability = entry.get("availability", entry.get("stock_status"))
    if availability is None or availability == "":
        return True
    normalized = str(availability).strip().lower().replace("-", "_").replace(" ", "_")
    return normalized in {
        "in_stock",
        "instock",
        "available",
        "true",
        "online_only",
        "in_store_only",
        "limited_availability",
    }


def parse_price_cache_entry(entry: dict[str, Any]) -> PriceCacheEntry | None:
    if not isinstance(entry, dict):
        logger.warning("Unexpected non-object PriceBuddy price cache entry ignored")
        return None
    warn_unexpected(entry, PRICE_CACHE_KEYS, "price cache")
    price = parse_decimal(entry.get("price", entry.get("current_price", entry.get("unit_price"))))
    if price is None:
        logger.warning("PriceBuddy price cache entry without numeric price ignored")
        return None
    price_type = str(entry.get("price_type") or ("sale" if entry.get("sale") else "standard"))
    return PriceCacheEntry(
        url_id=str(entry.get("url_id") or entry.get("id") or entry.get("link_id") or "") or None,
        url=entry.get("url") or entry.get("buy_url") or entry.get("product_url"),
        price=price,
        in_stock=parse_stock(entry),
        price_type=price_type,
        raw=dict(entry),
    )


def parse_product(payload: dict[str, Any]) -> PriceBuddyProduct:
    data = unwrap_data(payload)
    if not isinstance(data, dict):
        raise ValueError("PriceBuddy product payload is not an object")
    warn_unexpected(data, PRODUCT_KEYS, "product")

    product_id = data.get("id") or data.get("product_id")
    if product_id is None:
        raise ValueError("PriceBuddy product payload has no id")
    raw_entries = data.get("price_cache", data.get("prices", data.get("listings", [])))
    if not isinstance(raw_entries, list):
        logger.warning(
            "Unexpected PriceBuddy price cache shape ignored: %s", type(raw_entries).__name__
        )
        raw_entries = []

    entries = [parsed for entry in raw_entries if (parsed := parse_price_cache_entry(entry))]
    return PriceBuddyProduct(
        id=str(product_id),
        title=data.get("title"),
        price_cache=entries,
        raw=dict(data),
    )


class PriceBuddyClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        timeout: float = 30,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), headers=headers, timeout=timeout, transport=transport
        )

    async def __aenter__(self) -> "PriceBuddyClient":
        return self

    async def __aexit__(self, *_args: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def list_products(self) -> list[PriceBuddyProduct]:
        products: list[PriceBuddyProduct] = []
        page = 1
        while True:
            response = await self._client.get(
                "/api/products", params={"per_page": 100, "page": page}
            )
            response.raise_for_status()
            payload = response.json()
            data = unwrap_data(payload)
            if not isinstance(data, list):
                raise ValueError("PriceBuddy product list payload is not a list")
            products.extend(parse_product({"data": item}) for item in data)
            links = payload.get("links") or {}
            meta = payload.get("meta") or {}
            if not links.get("next") and not meta.get("next_page_url"):
                return products
            page += 1

    async def get_product(
        self, product_id: str | int, include_insights: bool = True
    ) -> PriceBuddyProduct:
        params = {"include": "insights"} if include_insights else None
        response = await self._client.get(f"/api/products/{product_id}", params=params)
        response.raise_for_status()
        return parse_product(response.json())

    async def create_product_or_link(
        self,
        title: str,
        url: str,
        product_id: str | int | None = None,
        **fields: Any,
    ) -> PriceBuddyProduct:
        payload = {"title": title, "url": url, **fields}
        if product_id is not None:
            payload["product_id"] = product_id
        response = await self._client.post("/api/products", json=payload)
        response.raise_for_status()
        return parse_product(response.json())

    async def preview_meta_extraction(self, url: str) -> dict[str, Any]:
        response = await self._client.post("/api/meta-extraction", json={"url": url})
        response.raise_for_status()
        data = unwrap_data(response.json())
        if not isinstance(data, dict):
            raise ValueError("PriceBuddy meta extraction payload is not an object")
        return data
