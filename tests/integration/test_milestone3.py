from decimal import Decimal

from sqlalchemy import select

from umbrella.models import CanonicalProduct, PriceObservation, PromoEvent, TrackedListing


async def test_household_routes_render_empty_database(client):
    for path in ["/", "/promos", "/approvals", "/add", "/settings", "/manifest.json"]:
        response = await client.get(path)
        assert response.status_code == 200, path
    assert "No staples match" in (await client.get("/")).text
    manifest = (await client.get("/manifest.json")).json()
    assert manifest["display"] == "standalone"
    assert manifest["icons"][0]["src"] == "/static/icons/icon.svg"


async def test_static_and_product_detail_render_with_seeded_data(client, seeded_listing):
    response = await client.get(f"/products/{seeded_listing['product_id']}")
    assert response.status_code == 200
    assert "Detergent pods" in response.text
    assert "Price history" in response.text
    assert "Retailer comparison" in response.text
    assert "Log local / receipt price" in response.text

    icon = await client.get("/static/icons/icon.svg")
    assert icon.status_code == 200
    assert "image/svg" in icon.headers["content-type"]


async def test_manual_receipt_observation_and_score_refresh(
    client, seeded_listing, session_factory
):
    response = await client.post(
        f"/api/products/{seeded_listing['product_id']}/observations/manual",
        json={
            "retailer_id": seeded_listing["retailer_id"],
            "raw_price": "35.00",
            "pack_qty": "84",
            "pack_unit": "count",
            "note": "curbside receipt",
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["price_type"] == "manual_receipt"
    assert body["source"] == "manual"
    assert Decimal(body["base_unit_qty"]) == Decimal("84")
    assert Decimal(body["effective_unit_price"]) == Decimal("0.4396")
    assert body["metadata_json"]["note"] == "curbside receipt"

    async with session_factory() as session:
        rows = list((await session.execute(select(PriceObservation))).scalars())
    assert len(rows) == 1
    assert rows[0].listing_id is None

    score = await client.get(f"/api/products/{seeded_listing['product_id']}/score?days=30")
    assert score.status_code == 200
    score_body = score.json()
    assert len(score_body["history"]) == 1
    assert score_body["history"][0]["price_type"] == "manual_receipt"

    detail = await client.get(f"/products/{seeded_listing['product_id']}")
    assert detail.status_code == 200
    assert "Manual receipts are diamonds" in detail.text


async def test_approval_discovered_listing_creates_tracked_listing(
    client, seeded_listing, session_factory
):
    create = await client.post(
        "/api/approvals",
        json={
            "item_type": "discovered_listing",
            "canonical_product_id": seeded_listing["product_id"],
            "retailer_id": seeded_listing["retailer_id"],
            "payload_json": {
                "url": "https://www.target.com/p/detergent-refill/-/A-999",
                "title": "Detergent refill",
                "pack_qty": "42",
                "pack_unit": "count",
            },
        },
    )
    assert create.status_code == 201
    approval_id = create.json()["id"]

    approve = await client.post(f"/api/approvals/{approval_id}/approve")
    assert approve.status_code == 200
    assert approve.json()["status"] == "approved"
    assert approve.json()["resolved_at"] is not None

    async with session_factory() as session:
        listing = await session.scalar(
            select(TrackedListing).where(
                TrackedListing.url == "https://www.target.com/p/detergent-refill/-/A-999"
            )
        )
    assert listing is not None
    assert listing.pack_qty == Decimal("42")
    assert listing.canonical_product_id == seeded_listing["product_id"]
    assert listing.pricebuddy_product_id == "42"
    assert listing.pricebuddy_link_id is None


async def test_approval_low_confidence_promo_creates_promo_event(
    client, seeded_listing, session_factory
):
    create = await client.post(
        "/api/approvals",
        json={
            "item_type": "low_confidence_promo",
            "retailer_id": seeded_listing["retailer_id"],
            "payload_json": {
                "raw_title": "20% off household essentials",
                "discount_type": "percent_off",
                "discount_value": "20",
                "scope_type": "category",
                "scope_keywords": ["household"],
                "promo_code": "HOME20",
                "expires_at": "2099-01-01T00:00:00+00:00",
            },
        },
    )
    assert create.status_code == 201
    approve = await client.post(f"/api/approvals/{create.json()['id']}/approve", json={})
    assert approve.status_code == 200

    async with session_factory() as session:
        promo = await session.scalar(
            select(PromoEvent).where(PromoEvent.raw_title == "20% off household essentials")
        )
    assert promo is not None
    assert promo.parse_status == "parsed"
    assert promo.promo_code == "HOME20"


async def test_rejecting_approval_has_no_side_effects(client, seeded_listing, session_factory):
    create = await client.post(
        "/api/approvals",
        json={
            "item_type": "discovered_listing",
            "canonical_product_id": seeded_listing["product_id"],
            "retailer_id": seeded_listing["retailer_id"],
            "payload_json": {
                "url": "https://example.com/rejected",
                "pack_qty": "1",
                "pack_unit": "count",
            },
        },
    )
    approval_id = create.json()["id"]
    reject = await client.post(f"/api/approvals/{approval_id}/reject")
    assert reject.status_code == 200
    assert reject.json()["status"] == "rejected"
    assert reject.json()["resolved_at"] is not None

    async with session_factory() as session:
        count = len(list((await session.execute(select(TrackedListing))).scalars()))
    assert count == 1


async def test_seeded_dashboard_promos_and_approvals_render(
    client, seeded_listing, session_factory
):
    from datetime import UTC, datetime, timedelta

    from umbrella.models import ApprovalQueueItem, PriceObservation, PromoEvent

    async with session_factory() as session:
        session.add(
            PriceObservation(
                canonical_product_id=seeded_listing["product_id"],
                listing_id=seeded_listing["listing_id"],
                retailer_id=seeded_listing["retailer_id"],
                raw_price=Decimal("20.00"),
                pack_qty=Decimal("84"),
                pack_unit="count",
                base_unit_qty=Decimal("84"),
                shipping_cost=Decimal("0"),
                tax_cost=Decimal("1.10"),
                landed_price=Decimal("21.10"),
                effective_unit_price=Decimal("0.2512"),
                price_type="standard",
                source="pricebuddy_sync",
                metadata_json={},
            )
        )
        session.add(
            PromoEvent(
                retailer_id=seeded_listing["retailer_id"],
                source="manual",
                raw_title="20% off household",
                parse_status="parsed",
                discount_type="percent_off",
                discount_value=Decimal("20"),
                scope_type="sitewide",
                scope_keywords=[],
                promo_code="HOME20",
                expires_at=datetime.now(UTC) + timedelta(days=3),
            )
        )
        session.add(
            ApprovalQueueItem(
                item_type="discovered_listing",
                canonical_product_id=seeded_listing["product_id"],
                retailer_id=seeded_listing["retailer_id"],
                payload_json={
                    "url": "https://example.com/candidate",
                    "title": "Candidate listing",
                    "pack_qty": "84",
                    "pack_unit": "count",
                },
            )
        )
        await session.commit()

    dashboard = await client.get("/")
    assert dashboard.status_code == 200
    assert "Detergent pods" in dashboard.text
    assert "$21.10" in dashboard.text
    assert "HOME20" in dashboard.text or "Promo" in dashboard.text

    promos = await client.get("/promos")
    assert promos.status_code == 200
    assert "20% off household" in promos.text
    assert "HOME20" in promos.text
    assert "Watched retailers" in promos.text

    approvals = await client.get("/approvals")
    assert approvals.status_code == 200
    assert "Candidate listing" in approvals.text
    assert "Approve" in approvals.text


async def test_household_form_flows(client, seeded_listing, session_factory):
    quick_add = await client.post(
        "/ui/products/quick-add",
        data={
            "name": "Paper towels",
            "category": "paper goods",
            "base_unit": "sheet",
            "target_unit_price": "0.01",
            "restock_urgency": "need_soon",
            "brand_keywords": "Bounty, Kirkland",
            "retailer_id": str(seeded_listing["retailer_id"]),
            "url": "https://www.target.com/p/paper-towels/-/A-1",
            "pack_qty": "12",
            "pack_unit": "sheet",
        },
        follow_redirects=False,
    )
    assert quick_add.status_code == 303

    urgency = await client.patch(
        f"/ui/products/{seeded_listing['product_id']}/urgency",
        data={"restock_urgency": "need_soon"},
    )
    assert urgency.status_code == 200
    assert "Need Soon" in urgency.text
    assert "Mark Watch" in urgency.text
    assert 'id="need-soon-count" hx-swap-oob="true">2<' in urgency.text
    second = await client.patch(
        f"/ui/products/{seeded_listing['product_id']}/urgency",
        data={"restock_urgency": "watch"},
    )
    assert second.status_code == 200
    assert "Mark Stocked" in second.text
    assert 'id="need-soon-count" hx-swap-oob="true">1<' in second.text

    manual = await client.post(
        f"/ui/products/{seeded_listing['product_id']}/observations/manual",
        data={
            "retailer_id": str(seeded_listing["retailer_id"]),
            "raw_price": "30",
            "pack_qty": "84",
            "pack_unit": "count",
            "note": "local shelf",
        },
        follow_redirects=False,
    )
    assert manual.status_code == 303

    promo = await client.post(
        "/ui/promos",
        data={
            "retailer_id": str(seeded_listing["retailer_id"]),
            "raw_title": "15% off staples",
            "discount_type": "percent_off",
            "discount_value": "15",
            "scope_type": "sitewide",
            "promo_code": "STAPLES15",
            "expires_at": "2099-01-01T00:00",
        },
        follow_redirects=False,
    )
    assert promo.status_code == 303

    async with session_factory() as session:
        products = list((await session.execute(select(CanonicalProduct))).scalars())
        promos = list((await session.execute(select(PromoEvent))).scalars())
    assert {product.name for product in products} == {"Detergent pods", "Paper towels"}
    assert any(item.promo_code == "STAPLES15" for item in promos)


async def test_manual_receipt_rejects_listing_from_another_retailer(
    client, seeded_listing, session_factory
):
    from umbrella.models import Retailer

    async with session_factory() as session:
        other = Retailer(name="Walmart", domain="walmart.com")
        session.add(other)
        await session.commit()
        other_id = other.id

    response = await client.post(
        f"/api/products/{seeded_listing['product_id']}/observations/manual",
        json={
            "retailer_id": other_id,
            "listing_id": seeded_listing["listing_id"],
            "raw_price": "30.00",
            "pack_qty": "84",
            "pack_unit": "count",
        },
    )
    assert response.status_code == 422
    assert "does not match" in response.text


async def test_preview_url_restricts_destinations_to_watched_public_retailers(
    client, seeded_listing
):
    allowed = await client.get(
        "/ui/preview-url",
        params={"url": "https://www.target.com/p/example"},
    )
    assert allowed.status_code == 200
    assert "Metadata" in allowed.text or "Price:" in allowed.text

    private = await client.get(
        "/ui/preview-url",
        params={"url": "http://127.0.0.1:8000/admin"},
    )
    assert private.status_code == 200
    assert "watched retailer domain" in private.text

    unrelated = await client.get(
        "/ui/preview-url",
        params={"url": "https://evil.example/product"},
    )
    assert unrelated.status_code == 200
    assert "watched retailer domain" in unrelated.text


async def test_promo_approval_rejects_invalid_and_system_payload_fields(
    client, seeded_listing
):
    invalid = await client.post(
        "/api/approvals",
        json={
            "item_type": "low_confidence_promo",
            "retailer_id": seeded_listing["retailer_id"],
            "payload_json": {"raw_title": "Bad discount", "discount_value": "not-a-number"},
        },
    )
    approve_invalid = await client.post(f"/api/approvals/{invalid.json()['id']}/approve")
    assert approve_invalid.status_code == 422

    system = await client.post(
        "/api/approvals",
        json={
            "item_type": "low_confidence_promo",
            "retailer_id": seeded_listing["retailer_id"],
            "payload_json": {"raw_title": "Forged", "id": 1, "parse_attempts": 99},
        },
    )
    approve_system = await client.post(f"/api/approvals/{system.json()['id']}/approve")
    assert approve_system.status_code == 422
    assert "system fields" in approve_system.text


async def test_web_ui_requires_household_authentication(client):
    anonymous = await client.get("/", headers={"Authorization": ""}, follow_redirects=False)
    assert anonymous.status_code == 303
    assert anonymous.headers["location"] == "/login"

    bad_login = await client.post(
        "/login",
        data={"password": "wrong"},
        headers={"Authorization": ""},
    )
    assert bad_login.status_code == 401

    good_login = await client.post(
        "/login",
        data={"password": "test-household-passcode"},
        headers={"Authorization": ""},
        follow_redirects=False,
    )
    assert good_login.status_code == 303
    assert "umbrella_auth=" in good_login.headers["set-cookie"]
    assert "HttpOnly" in good_login.headers["set-cookie"]


def test_urgency_partial_preserves_target_wrapper():
    html = (
        __import__("pathlib")
        .Path("src/umbrella/templates/partials/urgency_controls.html")
        .read_text()
    )
    assert 'id="urgency-controls-{{ product_id }}"' in html


async def test_listing_urls_must_match_retailer_domain(client, seeded_listing):
    response = await client.post(
        "/api/listings",
        json={
            "canonical_product_id": seeded_listing["product_id"],
            "retailer_id": seeded_listing["retailer_id"],
            "url": "http://169.254.169.254/latest/meta-data",
            "pack_qty": "84",
            "pack_unit": "count",
        },
    )
    assert response.status_code == 422

    mismatch = await client.post(
        "/api/listings",
        json={
            "canonical_product_id": seeded_listing["product_id"],
            "retailer_id": seeded_listing["retailer_id"],
            "url": "https://evil.example/product",
            "pack_qty": "84",
            "pack_unit": "count",
        },
    )
    assert mismatch.status_code == 422
    assert "retailer domain" in mismatch.text


async def test_unrelated_listing_patch_allowed_when_stored_url_is_legacy_mismatch(
    client, seeded_listing, session_factory
):
    async with session_factory() as session:
        listing = await session.get(TrackedListing, seeded_listing["listing_id"])
        listing.url = "https://legacy.example/product"
        await session.commit()

    response = await client.patch(
        f"/api/listings/{seeded_listing['listing_id']}", json={"active": False}
    )
    assert response.status_code == 200
    assert response.json()["active"] is False

    changed_retailer_url = await client.patch(
        f"/api/listings/{seeded_listing['listing_id']}", json={"pack_qty": "85"}
    )
    assert changed_retailer_url.status_code == 200


async def test_unlinked_manual_receipt_feeds_current_price_and_comparison(
    client, seeded_listing
):
    response = await client.post(
        f"/api/products/{seeded_listing['product_id']}/observations/manual",
        json={
            "retailer_id": seeded_listing["retailer_id"],
            "raw_price": "12.99",
            "pack_qty": "100",
            "pack_unit": "count",
        },
    )
    assert response.status_code == 201

    score = await client.get(f"/api/products/{seeded_listing['product_id']}/score")
    assert score.status_code == 200
    body = score.json()
    assert body["best_listing_id"] is None
    assert body["retailer_name"] == "Target"
    assert body["effective_unit_price"] is not None

    detail = await client.get(f"/products/{seeded_listing['product_id']}")
    assert detail.status_code == 200
    assert "$12.99" in detail.text
    assert "100" in detail.text and "count" in detail.text
    assert "Receipt" in detail.text


async def test_final_inline_rejection_renders_queue_empty_state(client, seeded_listing):
    create = await client.post(
        "/api/approvals",
        json={
            "item_type": "low_confidence_promo",
            "retailer_id": seeded_listing["retailer_id"],
            "payload_json": {"raw_title": "Reject me"},
        },
    )
    response = await client.post(
        f"/ui/approvals/{create.json()['id']}/reject",
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert "Queue is clear" in response.text


async def test_filtered_deal_cards_do_not_include_blank_oob_count(client, seeded_listing):
    response = await client.get("/partials/deals")
    assert response.status_code == 200
    assert "hx-swap-oob" not in response.text


async def test_out_of_stock_receipt_remains_visible_in_comparison(client, seeded_listing):
    response = await client.post(
        f"/api/products/{seeded_listing['product_id']}/observations/manual",
        json={
            "retailer_id": seeded_listing["retailer_id"],
            "raw_price": "12.99",
            "pack_qty": "100",
            "pack_unit": "count",
            "in_stock": False,
        },
    )
    assert response.status_code == 201

    detail = await client.get(f"/products/{seeded_listing['product_id']}")
    assert detail.status_code == 200
    assert "Receipt" in detail.text
    assert "Out" in detail.text
