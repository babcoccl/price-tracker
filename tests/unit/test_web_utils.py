from datetime import UTC, datetime

from umbrella.web import optional_datetime


def test_optional_datetime_interprets_naive_form_values_in_app_timezone():
    assert optional_datetime("2026-07-01T12:00", "America/New_York") == datetime(
        2026, 7, 1, 16, 0, tzinfo=UTC
    )
    assert optional_datetime("2026-01-01T12:00", "America/New_York") == datetime(
        2026, 1, 1, 17, 0, tzinfo=UTC
    )


def test_tracked_listing_rejects_executable_url_scheme():
    import pytest

    from umbrella.models import TrackedListing

    with pytest.raises(ValueError, match="http or https"):
        TrackedListing(
            canonical_product_id=1,
            retailer_id=1,
            url="javascript:alert(1)",
            pack_qty=1,
            pack_unit="count",
        )
