import json
import logging
import re
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import or_

from umbrella.api.deps import NotifierDep, PriceBuddyDep, SessionDep, SettingsDep, secrets_equal
from umbrella.models import TrackedListing
from umbrella.schemas.core import WebhookResult
from umbrella.services.sync import ingest_pricebuddy_product, listings_query, utcnow

logger = logging.getLogger(__name__)
router = APIRouter(tags=["pricebuddy"])
URL_RE = re.compile(r"https?://[^\s<>\"')]+")
PRODUCT_RE = re.compile(
    r"(?:product\s*id[\s#:=]*|product\s*#\s*|pricebuddy(?:\s*product)?[\s#:=]*)(\d+)(?![\d-])",
    re.I,
)


def flatten_payload(payload: dict[str, Any]) -> dict[str, Any]:
    flattened = dict(payload)
    for key in ("data", "payload", "message"):
        nested = payload.get(key)
        if isinstance(nested, dict):
            flattened.update(nested)
    return flattened


def find_key(payload: Any, names: set[str]) -> str | None:
    if isinstance(payload, dict):
        for key, value in payload.items():
            if key in names and value not in (None, ""):
                return str(value)
        for value in payload.values():
            found = find_key(value, names)
            if found:
                return found
    elif isinstance(payload, list):
        for item in payload:
            found = find_key(item, names)
            if found:
                return found
    return None


def extract_references(payload: dict[str, Any]) -> tuple[list[str], list[str]]:
    product_id = find_key(payload, {"product_id", "productId", "pricebuddy_product_id"})
    direct_url = find_key(payload, {"url", "product_url", "link", "buy_url"})
    text = "\n".join(
        str(value)
        for key, value in payload.items()
        if key in {"title", "body", "message", "text", "content"} and isinstance(value, str)
    )
    product_ids = [product_id] if product_id else []
    product_ids.extend(match.group(1) for match in PRODUCT_RE.finditer(text))
    urls = [direct_url] if direct_url else []
    urls.extend(URL_RE.findall(text))
    return list(dict.fromkeys(product_ids)), list(dict.fromkeys(urls))


async def fallback_listings(session) -> list[TrackedListing]:
    result = await session.execute(
        listings_query()
        .where(TrackedListing.active.is_(True), TrackedListing.pricebuddy_product_id.is_not(None))
        .order_by(TrackedListing.last_synced_at.asc().nulls_first(), TrackedListing.id)
        .limit(20)
    )
    return list(result.scalars())


async def resolve_listings(session, payload: dict[str, Any]) -> list[TrackedListing]:
    product_ids, urls = extract_references(payload)
    clauses = []
    if product_ids:
        clauses.append(TrackedListing.pricebuddy_product_id.in_(product_ids))
    if urls:
        clauses.append(TrackedListing.url.in_(urls))
        clauses.append(TrackedListing.pricebuddy_link_id.in_(urls))
    if clauses:
        reference_filter = or_(*clauses)
        result = await session.execute(
            listings_query().where(reference_filter, TrackedListing.active.is_(True))
        )
        active_matches = list(result.scalars())
        if active_matches:
            return active_matches
        if product_ids:
            return []
        result = await session.execute(listings_query().where(reference_filter).limit(1))
        if result.scalar_one_or_none() is not None:
            return []
        return await fallback_listings(session)

    return await fallback_listings(session)


@router.post("/hooks/pricebuddy", response_model=WebhookResult)
async def pricebuddy_webhook(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    client: PriceBuddyDep,
    notifier: NotifierDep,
):
    supplied = request.headers.get("x-webhook-secret", "")
    if not secrets_equal(supplied, settings.webhook_secret):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid webhook secret")

    content_type = request.headers.get("content-type", "")
    if "application/json" in content_type:
        try:
            payload = await request.json()
        except json.JSONDecodeError as exc:
            raise HTTPException(422, "Webhook payload must be valid JSON") from exc
    else:
        payload = dict((await request.form()).items())
    if not isinstance(payload, dict):
        raise HTTPException(422, "Webhook payload must be an object")
    payload = flatten_payload(payload)

    listings = await resolve_listings(session, payload)
    stats = {"processed": 0, "inserted": 0, "skipped": 0, "rejected": 0, "errors": 0}
    inserted_product_ids: set[int] = set()
    for listing in listings:
        stats["processed"] += 1
        if not listing.pricebuddy_product_id:
            stats["rejected"] += 1
            continue
        try:
            product = await client.get_product(listing.pricebuddy_product_id, include_insights=True)
        except Exception:
            logger.exception("PriceBuddy fetch failed for webhook listing %s", listing.id)
            stats["errors"] += 1
            continue
        status_name = await ingest_pricebuddy_product(
            session, product, listing, source="pricebuddy_webhook", dedupe=False
        )
        stats[status_name] += 1
        if status_name == "inserted":
            inserted_product_ids.add(listing.canonical_product_id)
        listing.last_synced_at = utcnow()

    await session.commit()
    if inserted_product_ids:
        from umbrella.services.alerts import alert_new_observations

        try:
            await alert_new_observations(session, notifier, inserted_product_ids)
        except Exception:
            logger.exception("Instant deal notification evaluation failed")
    return WebhookResult(received=True, **stats)
