"""Tests for products catalog, search, cart authoritative pricing, and wishlist."""

from __future__ import annotations

import httpx
import pytest


@pytest.mark.asyncio
async def test_product_listing_filtering_search_and_detail(
    client: httpx.AsyncClient, seeded_products
) -> None:
    resp = await client.get("/api/v1/products?page=1&per_page=2")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["products"]) == 2
    assert body["pagination"]["total"] == 4
    assert body["pagination"]["total_pages"] == 2
    assert body["pagination"]["has_next"] is True

    # Category filter
    dairy = await client.get("/api/v1/products?category=Dairy%20%26%20Bakery")
    assert dairy.status_code == 200
    assert len(dairy.json()["products"]) == 1
    assert dairy.json()["products"][0]["name"] == "A2 Desi Cow Milk 1L"

    # Search
    search = await client.get("/api/v1/products/search?q=mango")
    assert search.status_code == 200
    assert search.json()["count"] == 1
    assert search.json()["products"][0]["name"] == "Organic Alphonso Mangoes"

    # Single product detail & 404 envelope
    pid = seeded_products[0].product_id
    detail = await client.get(f"/api/v1/products/{pid}")
    assert detail.status_code == 200
    assert detail.json()["product_id"] == pid

    missing = await client.get("/api/v1/products/999999")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "PRODUCT_NOT_FOUND"


@pytest.mark.asyncio
async def test_cart_validation_authoritative_pricing_and_delivery_fee(
    client: httpx.AsyncClient, seeded_products
) -> None:
    mango, milk, _coffee, avocado = seeded_products

    # Under 499 -> 29 delivery fee added
    small_cart = await client.post(
        "/api/v1/cart/validate",
        json={"items": [{"product_id": milk.product_id, "quantity": 2}]},
    )
    assert small_cart.status_code == 200
    data = small_cart.json()
    assert data["subtotal"] == "171.00"
    assert data["delivery_fee"] == "29.00"
    assert data["total_amount"] == "200.00"
    assert data["all_in_stock"] is True

    # >= 499 -> free delivery (0.00)
    big_cart = await client.post(
        "/api/v1/cart/validate",
        json={"items": [{"product_id": mango.product_id, "quantity": 3}]},
    )
    assert big_cart.status_code == 200
    big = big_cart.json()
    assert big["subtotal"] == "747.00"
    assert big["delivery_fee"] == "0.00"
    assert big["total_amount"] == "747.00"

    # Out-of-stock item reflected accurately
    oos_cart = await client.post(
        "/api/v1/cart/validate",
        json={"items": [{"product_id": avocado.product_id, "quantity": 1}]},
    )
    assert oos_cart.status_code == 200
    assert oos_cart.json()["all_in_stock"] is False


@pytest.mark.asyncio
async def test_wishlist_toggle_list_and_remove(
    client: httpx.AsyncClient, customer_auth, seeded_products
) -> None:
    headers = customer_auth["headers"]
    mango = seeded_products[0]

    # Toggle add
    add_resp = await client.post(
        "/api/v1/wishlist/toggle",
        json={"product_id": mango.product_id},
        headers=headers,
    )
    assert add_resp.status_code == 200
    assert add_resp.json()["action"] == "added"
    assert add_resp.json()["in_wishlist"] is True

    # IDs & full list
    ids_resp = await client.get("/api/v1/wishlist/ids", headers=headers)
    assert ids_resp.status_code == 200
    assert ids_resp.json()["product_ids"] == [mango.product_id]

    list_resp = await client.get("/api/v1/wishlist", headers=headers)
    assert list_resp.status_code == 200
    assert list_resp.json()["count"] == 1

    # Toggle remove
    rem_resp = await client.post(
        "/api/v1/wishlist/toggle",
        json={"product_id": mango.product_id},
        headers=headers,
    )
    assert rem_resp.status_code == 200
    assert rem_resp.json()["action"] == "removed"
    assert rem_resp.json()["in_wishlist"] is False

    # Non-existent product returns 404
    bad = await client.post(
        "/api/v1/wishlist/toggle",
        json={"product_id": 999999},
        headers=headers,
    )
    assert bad.status_code == 404
