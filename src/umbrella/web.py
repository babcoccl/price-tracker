import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import time
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from umbrella.api.crud import validate_base_unit, validate_listing, validate_url_or_422
from umbrella.api.deps import (
    NotifierDep,
    PriceBuddyDep,
    SessionDep,
    SettingsDep,
    bearer_token,
    secrets_equal,
)
from umbrella.api.household import pricebuddy_if_configured
from umbrella.models import (
    ApprovalQueueItem,
    CanonicalProduct,
    PriceObservation,
    PromoEvent,
    Retailer,
    TrackedListing,
)
from umbrella.schemas.core import (
    ApprovalOverride,
    ManualObservationCreate,
    PromoEventCreate,
    RetailerCreate,
)
from umbrella.services.alerts import score_to_summary, send_household_digest
from umbrella.services.household import (
    approve_queue_item,
    create_manual_observation,
    get_approval_or_404,
    reject_queue_item,
)
from umbrella.services.scoring import score_active_products, score_product
from umbrella.services.sync import sync_all_listings
from umbrella.services.urls import hostname_matches, validate_store_url

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=BASE_DIR / "templates")
WEB_SESSION_SECONDS = 60 * 60 * 24 * 30


def web_auth_token(secret: str, expires_at: int) -> str:
    signature = hmac.new(
        secret.encode("ascii"),
        f"umbrella-web-auth:{expires_at}".encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
    return f"{expires_at}.{signature}"


def valid_web_auth_cookie(cookie: str, secret: str, now: int | None = None) -> bool:
    expiry_text, separator, _signature = cookie.partition(".")
    if not separator:
        return False
    try:
        expires_at = int(expiry_text)
    except ValueError:
        return False
    if expires_at <= int(now if now is not None else time.time()):
        return False
    return secrets_equal(cookie, web_auth_token(secret, expires_at))


def household_passcode(settings) -> str | None:
    return settings.household_passcode or None


async def require_web_auth(request: Request, settings: SettingsDep) -> None:
    if request.url.path in {"/login", "/manifest.json"}:
        return
    if secrets_equal(bearer_token(request), settings.umbrella_secret_key):
        return
    if valid_web_auth_cookie(
        request.cookies.get("umbrella_auth", ""), settings.umbrella_secret_key
    ):
        return
    raise HTTPException(303, headers={"Location": "/login"})


router = APIRouter(tags=["household-ui"], dependencies=[Depends(require_web_auth)])

VERDICT_LABELS = {
    "stock_up": "Stock Up",
    "good_buy": "Good Buy",
    "normal": "Normal",
    "fake_sale": "Fake Sale",
}
URGENCY_LABELS = {"need_soon": "Need Soon", "watch": "Watch", "stocked": "Stocked"}


def aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def template(request: Request, name: str, context: dict[str, Any], status_code: int = 200):
    return templates.TemplateResponse(
        request=request,
        name=name,
        context={
            "request": request,
            "verdict_labels": VERDICT_LABELS,
            "urgency_labels": URGENCY_LABELS,
            **context,
        },
        status_code=status_code,
    )


def redirect(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=303)


def csv_words(value: str | None) -> list[str]:
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def optional_decimal(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise HTTPException(422, f"Invalid decimal value: {value}") from exc


def required_decimal(value: Any, field: str) -> Decimal:
    parsed = optional_decimal(value)
    if parsed is None or parsed <= 0:
        raise HTTPException(422, f"{field} must be greater than zero")
    return parsed


def optional_datetime(value: Any, timezone_name: str = "UTC") -> datetime | None:
    if value in (None, ""):
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError as exc:
        raise HTTPException(422, f"Invalid datetime value: {value}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ZoneInfo(timezone_name))
    return parsed.astimezone(UTC)


def form_bool(data: Any, key: str) -> bool:
    return data.get(key) in {"on", "true", "1", "yes"}


async def commit_or_409(session) -> None:
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(409, "Resource conflicts with existing catalog data") from exc


async def filtered_deals(session, filters: dict[str, str | None]):
    scores = await score_active_products(session)
    verdict = filters.get("verdict") or "all"
    category = filters.get("category") or ""
    urgency = filters.get("restock_urgency") or ""
    query = (filters.get("q") or "").strip().lower()
    if verdict != "all":
        scores = [score for score in scores if score.verdict == verdict]
    if category:
        scores = [score for score in scores if score.category == category]
    if urgency:
        scores = [score for score in scores if score.restock_urgency == urgency]
    if query:
        product_ids = [score.canonical_product_id for score in scores]
        brand_rows = await session.execute(
            select(CanonicalProduct.id, CanonicalProduct.brand_keywords).where(
                CanonicalProduct.id.in_(product_ids)
            )
        )
        brands = {product_id: keywords or [] for product_id, keywords in brand_rows}
        scores = [
            score
            for score in scores
            if query in score.product_name.lower()
            or any(
                query in keyword.lower()
                for keyword in brands.get(score.canonical_product_id, [])
            )
        ]
    return [score_to_summary(score) for score in scores]


async def dashboard_context(session, filters: dict[str, str | None]) -> dict[str, Any]:
    all_scores = await score_active_products(session)
    deals = await filtered_deals(session, filters)
    pending = await session.scalar(
        select(func.count(ApprovalQueueItem.id)).where(ApprovalQueueItem.status == "pending")
    )
    categories = sorted({score.category for score in all_scores})
    counts = {
        "stock_up": sum(1 for score in all_scores if score.verdict == "stock_up"),
        "good_buy": sum(1 for score in all_scores if score.verdict == "good_buy"),
        "need_soon": sum(1 for score in all_scores if score.restock_urgency == "need_soon"),
        "pending": pending or 0,
    }
    return {"deals": deals, "counts": counts, "categories": categories, "filters": filters}


@router.get("/manifest.json")
async def manifest():
    return JSONResponse(
        {
            "name": "Umbrella Price Intelligence",
            "short_name": "Umbrella",
            "start_url": "/",
            "scope": "/",
            "display": "standalone",
            "background_color": "#f7f5f0",
            "theme_color": "#0f766e",
            "icons": [
                {
                    "src": "/static/icons/icon.svg",
                    "sizes": "any",
                    "type": "image/svg+xml",
                    "purpose": "any maskable",
                }
            ],
        }
    )


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    return template(request, "login.html", {"error": None})


@router.post("/login", response_class=HTMLResponse)
async def login_form(request: Request, settings: SettingsDep):
    data = await request.form()
    password = str(data.get("password", ""))
    expected = household_passcode(settings)
    if expected is None:
        return template(
            request,
            "login.html",
            {"error": "Set HOUSEHOLD_PASSCODE before using household login"},
            status_code=503,
        )
    if not secrets_equal(password, expected):
        return template(
            request, "login.html", {"error": "Incorrect household passcode"}, status_code=401
        )
    response = redirect("/")
    response.set_cookie(
        "umbrella_auth",
        web_auth_token(settings.umbrella_secret_key, int(time.time()) + WEB_SESSION_SECONDS),
        max_age=WEB_SESSION_SECONDS,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
    )
    return response


@router.get("/", response_class=HTMLResponse)
async def dashboard(
    request: Request,
    session: SessionDep,
    verdict: str = "all",
    category: str = "",
    restock_urgency: str = "",
    q: str = "",
):
    filters = {
        "verdict": verdict,
        "category": category,
        "restock_urgency": restock_urgency,
        "q": q,
    }
    context = await dashboard_context(session, filters)
    return template(request, "index.html", context)


@router.get("/partials/deals", response_class=HTMLResponse)
async def deal_cards_partial(
    request: Request,
    session: SessionDep,
    verdict: str = "all",
    category: str = "",
    restock_urgency: str = "",
    q: str = "",
):
    filters = {
        "verdict": verdict,
        "category": category,
        "restock_urgency": restock_urgency,
        "q": q,
    }
    context = await dashboard_context(session, filters)
    return template(request, "partials/deal_cards.html", context)


@router.patch("/ui/products/{product_id}/urgency", response_class=HTMLResponse)
async def update_urgency(product_id: int, request: Request, session: SessionDep):
    product = await session.get(CanonicalProduct, product_id)
    if product is None:
        raise HTTPException(404, "Product not found")
    data = await request.form()
    urgency = str(data.get("restock_urgency", ""))
    if urgency not in URGENCY_LABELS:
        raise HTTPException(422, "Invalid restock urgency")
    product.restock_urgency = urgency
    await commit_or_409(session)
    need_soon_count = await session.scalar(
        select(func.count(CanonicalProduct.id)).where(
            CanonicalProduct.active.is_(True),
            CanonicalProduct.restock_urgency == "need_soon",
        )
    )
    return template(
        request,
        "partials/urgency_controls.html",
        {
            "product_id": product_id,
            "restock_urgency": urgency,
            "need_soon_count": need_soon_count or 0,
        },
    )


async def listing_rows(session, product_id: int):
    result = await session.execute(
        select(TrackedListing, Retailer)
        .join(Retailer, TrackedListing.retailer_id == Retailer.id)
        .where(TrackedListing.canonical_product_id == product_id)
        .order_by(Retailer.name, TrackedListing.id)
    )
    rows = []
    for listing, retailer in result.all():
        observation = await session.scalar(
            select(PriceObservation)
            .where(PriceObservation.listing_id == listing.id)
            .order_by(PriceObservation.observed_at.desc(), PriceObservation.id.desc())
            .limit(1)
        )
        if observation is None:
            observation = await session.scalar(
                select(PriceObservation)
                .where(
                    PriceObservation.canonical_product_id == product_id,
                    PriceObservation.retailer_id == retailer.id,
                    PriceObservation.listing_id.is_(None),
                    PriceObservation.price_type == "manual_receipt",
                )
                .order_by(PriceObservation.observed_at.desc(), PriceObservation.id.desc())
                .limit(1)
            )
        rows.append({"listing": listing, "retailer": retailer, "observation": observation})
    return rows


def chart_payload(score) -> dict[str, Any]:
    points = [
        {
            "x": point.observed_at.isoformat(),
            "y": float(point.effective_unit_price),
            "price_type": point.price_type,
        }
        for point in reversed(score.history)
    ]
    return {
        "points": points,
        "median_90d": float(score.median_90d) if score.median_90d is not None else None,
        "target_unit_price": None,
    }


async def product_detail_context(session, product_id: int, days: int) -> dict[str, Any]:
    score = await score_product(session, product_id, history_days=days)
    if score is None:
        raise HTTPException(404, "Product not found")
    product = await session.get(CanonicalProduct, product_id)
    chart = chart_payload(score)
    chart["target_unit_price"] = (
        float(product.target_unit_price) if product.target_unit_price is not None else None
    )
    retailers = list((await session.execute(select(Retailer).order_by(Retailer.name))).scalars())
    return {
        "product": product,
        "score": score,
        "days": days,
        "rows": await listing_rows(session, product_id),
        "retailers": retailers,
        "chart_json": json.dumps(chart),
    }


@router.get("/products/{product_id}", response_class=HTMLResponse)
async def product_detail(
    request: Request, product_id: int, session: SessionDep, days: int = 90
):
    if days not in {30, 90, 180, 365}:
        days = 90
    context = await product_detail_context(session, product_id, days)
    return template(request, "product_detail.html", context)


@router.get("/ui/products/{product_id}/score")
async def product_score_json(product_id: int, session: SessionDep, days: int = 90):
    score = await score_product(session, product_id, history_days=days)
    if score is None:
        raise HTTPException(404, "Product not found")
    product = await session.get(CanonicalProduct, product_id)
    payload = chart_payload(score)
    payload["target_unit_price"] = (
        float(product.target_unit_price) if product.target_unit_price is not None else None
    )
    return payload


@router.post("/ui/products/{product_id}/observations/manual")
async def manual_observation_form(product_id: int, request: Request, session: SessionDep):
    data = await request.form()
    payload = ManualObservationCreate(
        retailer_id=int(data["retailer_id"]),
        raw_price=required_decimal(data.get("raw_price"), "raw_price"),
        pack_qty=required_decimal(data.get("pack_qty"), "pack_qty"),
        pack_unit=str(data.get("pack_unit", "")),
        note=str(data.get("note") or "") or None,
    )
    await create_manual_observation(session, product_id, payload)
    await commit_or_409(session)
    return redirect(f"/products/{product_id}#log-price")


@router.post("/ui/products/{product_id}/listings")
async def add_listing_form(product_id: int, request: Request, session: SessionDep):
    data = await request.form()
    retailer_id = int(data["retailer_id"])
    pack_qty = required_decimal(data.get("pack_qty"), "pack_qty")
    pack_unit = str(data.get("pack_unit", ""))
    url = str(data.get("url", "")).strip()
    if not url:
        raise HTTPException(422, "url is required")
    validate_url_or_422(url)
    await validate_listing(session, product_id, retailer_id, pack_qty, pack_unit, url=url)
    listing = TrackedListing(
        canonical_product_id=product_id,
        retailer_id=retailer_id,
        url=url,
        pack_qty=pack_qty,
        pack_unit=pack_unit.strip().lower(),
    )
    session.add(listing)
    await commit_or_409(session)
    return redirect(f"/products/{product_id}#listings")


async def preview_destination_allowed(session, url: str) -> bool:
    try:
        validate_store_url(url)
        parsed = urlparse(url.strip())
        port = parsed.port
    except ValueError:
        return False
    if port not in (None, 80, 443) or parsed.hostname is None:
        return False
    try:
        if not ipaddress.ip_address(parsed.hostname).is_global:
            return False
    except ValueError:
        pass
    result = await session.execute(select(Retailer.domain))
    return any(hostname_matches(domain, parsed.hostname) for domain in result.scalars())


@router.get("/ui/preview-url", response_class=HTMLResponse)
async def preview_url(request: Request, url: str, session: SessionDep, client: PriceBuddyDep):
    if not await preview_destination_allowed(session, url):
        body = (
            "<strong>Preview unavailable</strong>"
            "<span>Use a public http(s) URL from a watched retailer domain.</span>"
        )
        return template(request, "partials/preview.html", {"preview_html": body})
    try:
        metadata = await client.preview_meta_extraction(url)
        title = metadata.get("title") or metadata.get("name") or "Metadata available"
        price = metadata.get("price") or metadata.get("current_price") or "not detected"
        body = f"<strong>{escape(str(title))}</strong><span>Price: {escape(str(price))}</span>"
    except Exception:
        logger.info("PriceBuddy preview failed", exc_info=True)
        body = (
            "<strong>Preview unavailable</strong>"
            "<span>PriceBuddy is unreachable or returned partial metadata.</span>"
        )
    return template(request, "partials/preview.html", {"preview_html": body})


@router.post("/ui/listings/{listing_id}/edit")
async def edit_listing_form(listing_id: int, request: Request, session: SessionDep):
    listing = await session.get(TrackedListing, listing_id)
    if listing is None:
        raise HTTPException(404, "Listing not found")
    data = await request.form()
    pack_qty = required_decimal(data.get("pack_qty"), "pack_qty")
    pack_unit = str(data.get("pack_unit", ""))
    await validate_listing(
        session,
        listing.canonical_product_id,
        listing.retailer_id,
        pack_qty,
        pack_unit,
        listing.ignore_price_below,
        listing.ignore_price_above,
    )
    listing.pack_qty = pack_qty
    listing.pack_unit = pack_unit.strip().lower()
    listing.active = form_bool(data, "active")
    await commit_or_409(session)
    return redirect(f"/products/{listing.canonical_product_id}#listings")


@router.post("/ui/listings/{listing_id}/delete")
async def delete_listing_form(listing_id: int, session: SessionDep):
    listing = await session.get(TrackedListing, listing_id)
    if listing is None:
        raise HTTPException(404, "Listing not found")
    product_id = listing.canonical_product_id
    await session.delete(listing)
    await commit_or_409(session)
    return redirect(f"/products/{product_id}#listings")


@router.get("/promos", response_class=HTMLResponse)
async def promos_page(request: Request, session: SessionDep):
    now = datetime.now(UTC)
    promo_rows = list(
        (
            await session.execute(
                select(PromoEvent, Retailer)
                .outerjoin(Retailer, PromoEvent.retailer_id == Retailer.id)
                .where((PromoEvent.expires_at.is_(None)) | (PromoEvent.expires_at >= now))
                .order_by(PromoEvent.expires_at.asc().nulls_last(), PromoEvent.created_at.desc())
            )
        ).all()
    )
    retailers = list((await session.execute(select(Retailer).order_by(Retailer.name))).scalars())
    promo_groups: dict[str, list] = {}
    for promo, retailer in promo_rows:
        group = retailer.name if retailer else "Household / unknown retailer"
        promo_groups.setdefault(group, []).append((promo, retailer))
    return template(
        request,
        "promos.html",
        {"promo_groups": promo_groups, "retailers": retailers, "now": now},
    )


@router.get("/retailers", response_class=HTMLResponse)
async def retailers_page():
    return redirect("/promos#retailers")


@router.post("/ui/promos")
async def add_promo_form(request: Request, session: SessionDep, settings: SettingsDep):
    data = await request.form()
    payload = PromoEventCreate(
        retailer_id=int(data["retailer_id"]) if data.get("retailer_id") else None,
        raw_title=str(data.get("raw_title", "")).strip(),
        raw_body=str(data.get("raw_body") or "") or None,
        discount_type=str(data.get("discount_type") or "") or None,
        discount_value=optional_decimal(data.get("discount_value")),
        min_spend=optional_decimal(data.get("min_spend")),
        scope_type=str(data.get("scope_type") or "") or None,
        scope_keywords=csv_words(str(data.get("scope_keywords") or "")),
        promo_code=str(data.get("promo_code") or "") or None,
        starts_at=optional_datetime(data.get("starts_at"), settings.tz),
        expires_at=optional_datetime(data.get("expires_at"), settings.tz),
        source="manual",
        parse_status="parsed",
    )
    if not payload.raw_title:
        raise HTTPException(422, "raw_title is required")
    if payload.retailer_id is None:
        raise HTTPException(422, "retailer_id is required for manual promos")
    if payload.expires_at is None:
        raise HTTPException(422, "expires_at is required for manual promos")
    session.add(PromoEvent(**payload.model_dump()))
    await commit_or_409(session)
    return redirect("/promos")


@router.post("/ui/promos/{promo_id}/delete")
async def delete_promo_form(promo_id: int, session: SessionDep):
    promo = await session.get(PromoEvent, promo_id)
    if promo is None:
        raise HTTPException(404, "Promo not found")
    await session.delete(promo)
    await commit_or_409(session)
    return redirect("/promos")


@router.post("/ui/retailers")
async def add_retailer_form(request: Request, session: SessionDep):
    data = await request.form()
    payload = RetailerCreate(
        name=str(data.get("name", "")).strip(),
        domain=str(data.get("domain", "")).strip(),
        shipping_threshold=optional_decimal(data.get("shipping_threshold")),
        flat_shipping=optional_decimal(data.get("flat_shipping")) or Decimal("0"),
        estimated_tax_rate=optional_decimal(data.get("estimated_tax_rate")) or Decimal("0"),
        membership_active=form_bool(data, "membership_active"),
        watch_storewide_promos=form_bool(data, "watch_storewide_promos"),
        sender_domains=csv_words(str(data.get("sender_domains") or "")),
        slickdeals_aliases=csv_words(str(data.get("slickdeals_aliases") or "")),
    )
    if not payload.name or not payload.domain:
        raise HTTPException(422, "Retailer name and domain are required")
    session.add(Retailer(**payload.model_dump()))
    await commit_or_409(session)
    return redirect("/promos#retailers")


@router.post("/ui/retailers/{retailer_id}")
async def update_retailer_form(retailer_id: int, request: Request, session: SessionDep):
    retailer = await session.get(Retailer, retailer_id)
    if retailer is None:
        raise HTTPException(404, "Retailer not found")
    data = await request.form()
    retailer.name = str(data.get("name") or retailer.name).strip()
    retailer.domain = str(data.get("domain") or retailer.domain).strip()
    retailer.shipping_threshold = optional_decimal(data.get("shipping_threshold"))
    retailer.flat_shipping = optional_decimal(data.get("flat_shipping")) or Decimal("0")
    retailer.estimated_tax_rate = optional_decimal(data.get("estimated_tax_rate")) or Decimal("0")
    retailer.membership_active = form_bool(data, "membership_active")
    retailer.watch_storewide_promos = form_bool(data, "watch_storewide_promos")
    retailer.sender_domains = csv_words(str(data.get("sender_domains") or ""))
    retailer.slickdeals_aliases = csv_words(str(data.get("slickdeals_aliases") or ""))
    await commit_or_409(session)
    return redirect("/promos#retailers")


async def approval_page_context(session):
    result = await session.execute(
        select(ApprovalQueueItem, CanonicalProduct, Retailer)
        .outerjoin(CanonicalProduct, ApprovalQueueItem.canonical_product_id == CanonicalProduct.id)
        .outerjoin(Retailer, ApprovalQueueItem.retailer_id == Retailer.id)
        .where(ApprovalQueueItem.status == "pending")
        .order_by(ApprovalQueueItem.created_at.asc())
    )
    products = list(
        (
            await session.execute(select(CanonicalProduct).order_by(CanonicalProduct.name))
        ).scalars()
    )
    return {"items": result.all(), "products": products}


@router.get("/approvals", response_class=HTMLResponse)
async def approvals_page(request: Request, session: SessionDep):
    return template(request, "approvals.html", await approval_page_context(session))


@router.post("/ui/approvals/{approval_id}/approve")
async def approve_form(
    approval_id: int,
    request: Request,
    session: SessionDep,
    client: PriceBuddyDep,
    settings: SettingsDep,
):
    data = await request.form()
    overrides = ApprovalOverride(
        canonical_product_id=(
            int(data["canonical_product_id"]) if data.get("canonical_product_id") else None
        ),
        pack_qty=optional_decimal(data.get("pack_qty")),
        pack_unit=str(data.get("pack_unit") or "") or None,
        discount_type=str(data.get("discount_type") or "") or None,
        discount_value=optional_decimal(data.get("discount_value")),
        promo_code=str(data.get("promo_code") or "") or None,
    )
    item = await get_approval_or_404(session, approval_id)
    await approve_queue_item(session, item, overrides, pricebuddy_if_configured(settings, client))
    await commit_or_409(session)
    if request.headers.get("HX-Request"):
        return template(
            request, "partials/approval_items.html", await approval_page_context(session)
        )
    return redirect("/approvals")


@router.post("/ui/approvals/{approval_id}/reject")
async def reject_form(approval_id: int, request: Request, session: SessionDep):
    item = await get_approval_or_404(session, approval_id)
    await reject_queue_item(session, item)
    await commit_or_409(session)
    if request.headers.get("HX-Request"):
        return template(
            request, "partials/approval_items.html", await approval_page_context(session)
        )
    return redirect("/approvals")


@router.get("/add", response_class=HTMLResponse)
async def add_page(request: Request, session: SessionDep):
    retailers = list((await session.execute(select(Retailer).order_by(Retailer.name))).scalars())
    return template(request, "add.html", {"retailers": retailers})


@router.post("/ui/products/quick-add")
async def quick_add_form(request: Request, session: SessionDep):
    data = await request.form()
    product = CanonicalProduct(
        name=str(data.get("name", "")).strip(),
        category=str(data.get("category") or "general").strip() or "general",
        base_unit=str(data.get("base_unit", "")).strip(),
        target_unit_price=optional_decimal(data.get("target_unit_price")),
        restock_urgency=str(data.get("restock_urgency") or "watch"),
        brand_keywords=csv_words(str(data.get("brand_keywords") or "")),
        notes=str(data.get("notes") or "") or None,
    )
    if not product.name or not product.base_unit:
        raise HTTPException(422, "Product name and base unit are required")
    validate_base_unit(product.base_unit)
    session.add(product)
    await session.flush()
    url = str(data.get("url") or "").strip()
    if url:
        validate_url_or_422(url)
        retailer_id = int(data["retailer_id"])
        pack_qty = required_decimal(data.get("pack_qty"), "pack_qty")
        pack_unit = str(data.get("pack_unit", ""))
        await validate_listing(session, product.id, retailer_id, pack_qty, pack_unit, url=url)
        session.add(
            TrackedListing(
                canonical_product_id=product.id,
                retailer_id=retailer_id,
                url=url,
                pack_qty=pack_qty,
                pack_unit=pack_unit.strip().lower(),
            )
        )
    await commit_or_409(session)
    return redirect(f"/products/{product.id}")


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    client: PriceBuddyDep,
):
    db_connected = False
    try:
        await session.execute(text("SELECT 1"))
        db_connected = True
    except Exception:
        logger.info("Database status check failed", exc_info=True)
    pricebuddy_configured = bool(
        settings.pricebuddy_url
        and settings.pricebuddy_api_key
        and settings.pricebuddy_api_key != "replace_after_first_boot"
    )
    pricebuddy_reachable = False
    if pricebuddy_configured:
        try:
            await asyncio.wait_for(client.list_products(), timeout=2)
            pricebuddy_reachable = True
        except Exception:
            logger.info("PriceBuddy reachability check failed", exc_info=True)
    last_sync = await session.scalar(select(func.max(TrackedListing.last_synced_at)))
    ntfy_configured = "replace_with_private_topic" not in settings.ntfy_url
    return template(
        request,
        "settings.html",
        {
            "db_connected": db_connected,
            "pricebuddy_configured": pricebuddy_configured,
            "pricebuddy_reachable": pricebuddy_reachable,
            "ntfy_configured": ntfy_configured,
            "last_sync": last_sync,
        },
    )


@router.post("/ui/actions/sync", response_class=HTMLResponse)
async def run_sync_action(session: SessionDep, client: PriceBuddyDep, notifier: NotifierDep):
    stats = await sync_all_listings(session, client, notifier=notifier)
    return HTMLResponse(
        "<div class='notice success'>Sync complete: "
        f"{stats['processed']} processed, {stats['inserted']} inserted, "
        f"{stats['errors']} errors.</div>"
    )


@router.post("/ui/actions/test-notification", response_class=HTMLResponse)
async def test_notification_action(notifier: NotifierDep):
    try:
        sent = await notifier.send(
            "Umbrella test notification",
            "Notification routing is configured correctly.",
            priority="default",
            tags=["white_check_mark"],
        )
        detail = "delivered" if sent else "notifier is not configured"
        css = "success" if sent else "warning"
    except Exception as exc:
        sent = False
        detail = str(exc)
        css = "danger"
    return HTMLResponse(f"<div class='notice {css}'>Test notification {detail}.</div>")


@router.post("/ui/actions/digest-preview", response_class=HTMLResponse)
async def digest_preview_action(request: Request, session: SessionDep, notifier: NotifierDep):
    result = await send_household_digest(session, notifier, dry_run=True)
    return template(request, "partials/digest_preview.html", {"digest": result.payload})
