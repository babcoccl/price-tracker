async def test_catalog_requires_api_key(client):
    response = await client.get("/api/retailers", headers={"Authorization": "Bearer wrong"})
    assert response.status_code == 401


async def test_health_and_ready(client):
    health = await client.get("/health")
    ready = await client.get("/ready")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready"}


async def test_retailer_product_and_listing_crud(client):
    retailer_payload = {
        "name": "Target",
        "domain": "target.com",
        "shipping_threshold": "35.00",
        "flat_shipping": "5.00",
        "estimated_tax_rate": "0.0550",
    }
    retailer_response = await client.post("/api/retailers", json=retailer_payload)
    assert retailer_response.status_code == 201
    retailer = retailer_response.json()

    product_response = await client.post(
        "/api/products", json={"name": "Paper towels", "base_unit": "sheet"}
    )
    assert product_response.status_code == 201
    product = product_response.json()

    listing_payload = {
        "canonical_product_id": product["id"],
        "retailer_id": retailer["id"],
        "url": "https://www.target.com/p/paper-towels/-/A-123",
        "pricebuddy_product_id": "42",
        "pricebuddy_link_id": "7",
        "pack_qty": "12",
        "pack_unit": "sheet",
    }
    listing_response = await client.post("/api/listings", json=listing_payload)
    assert listing_response.status_code == 201
    listing = listing_response.json()
    assert listing["last_synced_at"] is None

    patch_response = await client.patch(
        f"/api/listings/{listing['id']}", json={"ignore_price_below": "5.00"}
    )
    assert patch_response.status_code == 200
    assert patch_response.json()["ignore_price_below"] == "5.00"

    assert (await client.get("/api/retailers")).json()[0]["domain"] == "target.com"
    assert (await client.get(f"/api/products/{product['id']}")).json()["name"] == "Paper towels"
    assert (await client.get(f"/api/listings/{listing['id']}")).status_code == 200
    assert (await client.delete(f"/api/listings/{listing['id']}")).status_code == 204
    assert (await client.delete(f"/api/products/{product['id']}")).status_code == 204
    assert (await client.delete(f"/api/retailers/{retailer['id']}")).status_code == 204


async def test_duplicate_catalog_entries_return_conflict(client):
    payload = {"name": "Target", "domain": "target.com"}
    assert (await client.post("/api/retailers", json=payload)).status_code == 201
    assert (await client.post("/api/retailers", json=payload)).status_code == 409


async def test_patch_rejects_null_for_required_fields(client):
    product = (
        await client.post("/api/products", json={"name": "Detergent", "base_unit": "count"})
    ).json()
    response = await client.patch(f"/api/products/{product['id']}", json={"name": None})
    assert response.status_code == 422


async def test_listing_url_edit_clears_pricebuddy_links(client):
    retailer = (
        await client.post("/api/retailers", json={"name": "Target", "domain": "target.com"})
    ).json()
    product = (
        await client.post("/api/products", json={"name": "Detergent", "base_unit": "count"})
    ).json()
    listing = (
        await client.post(
            "/api/listings",
            json={
                "canonical_product_id": product["id"],
                "retailer_id": retailer["id"],
                "url": "https://www.target.com/p/detergent/-/A-123",
                "pricebuddy_product_id": "42",
                "pricebuddy_link_id": "7",
                "pack_qty": "84",
                "pack_unit": "count",
            },
        )
    ).json()

    response = await client.patch(
        f"/api/listings/{listing['id']}",
        json={"url": "https://www.target.com/p/detergent/-/A-456"},
    )
    assert response.status_code == 200
    assert response.json()["pricebuddy_product_id"] is None
    assert response.json()["pricebuddy_link_id"] is None


async def test_product_base_unit_cannot_change_after_listing_exists(client):
    retailer = (
        await client.post("/api/retailers", json={"name": "Target", "domain": "target.com"})
    ).json()
    product = (
        await client.post("/api/products", json={"name": "Detergent", "base_unit": "count"})
    ).json()
    listing_response = await client.post(
        "/api/listings",
        json={
            "canonical_product_id": product["id"],
            "retailer_id": retailer["id"],
            "url": "https://www.target.com/p/detergent/-/A-123",
            "pack_qty": "84",
            "pack_unit": "count",
        },
    )
    assert listing_response.status_code == 201
    response = await client.patch(f"/api/products/{product['id']}", json={"base_unit": "oz"})
    assert response.status_code == 409


async def test_listing_rejects_nonpositive_pack_qty(client):
    retailer = (
        await client.post("/api/retailers", json={"name": "Target", "domain": "target.com"})
    ).json()
    product = (
        await client.post("/api/products", json={"name": "Detergent", "base_unit": "count"})
    ).json()
    response = await client.post(
        "/api/listings",
        json={
            "canonical_product_id": product["id"],
            "retailer_id": retailer["id"],
            "url": "https://www.target.com/p/detergent/-/A-123",
            "pack_qty": "0",
            "pack_unit": "count",
        },
    )
    assert response.status_code == 422


async def test_listing_rejects_incompatible_pack_unit(client):
    retailer = (
        await client.post("/api/retailers", json={"name": "Target", "domain": "target.com"})
    ).json()
    product = (
        await client.post("/api/products", json={"name": "Detergent", "base_unit": "count"})
    ).json()
    response = await client.post(
        "/api/listings",
        json={
            "canonical_product_id": product["id"],
            "retailer_id": retailer["id"],
            "url": "https://www.target.com/p/detergent/-/A-123",
            "pack_qty": "1",
            "pack_unit": "oz",
        },
    )
    assert response.status_code == 422
