from decimal import Decimal

from umbrella.adapters.pricebuddy import PriceBuddyProduct, PriceCacheEntry
from umbrella.models import TrackedListing
from umbrella.services.sync import select_price_cache_entry


def entry(url_id: str, url: str) -> PriceCacheEntry:
    return PriceCacheEntry(url_id=url_id, url=url, price=Decimal("10"), in_stock=True)


def test_multi_listing_product_requires_matching_link_or_url():
    listing = TrackedListing(
        url="https://example.com/mine", pricebuddy_link_id="7", pack_qty=1, pack_unit="count"
    )
    product = PriceBuddyProduct(
        id="42",
        title="Product",
        price_cache=[
            entry("8", "https://example.com/other"),
            entry("9", "https://example.com/other2"),
        ],
        raw={},
    )
    assert select_price_cache_entry(product, listing) is None

    product.price_cache.append(entry("7", "https://example.com/mine"))
    assert select_price_cache_entry(product, listing).url_id == "7"


def test_single_price_cache_entry_does_not_fallback_to_unmatched_listing():
    listing = TrackedListing(
        url="https://example.com/mine", pricebuddy_link_id="7", pack_qty=1, pack_unit="count"
    )
    product = PriceBuddyProduct(
        id="42",
        title="Product",
        price_cache=[entry("8", "https://example.com/other")],
        raw={},
    )
    assert select_price_cache_entry(product, listing) is None
