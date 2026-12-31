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


def test_web_auth_cookie_expires_even_when_signature_is_valid():
    import time

    from umbrella.web import valid_web_auth_cookie, web_auth_token

    secret = "test-api-secret"
    expired = web_auth_token(secret, int(time.time()) - 1)
    current = web_auth_token(secret, int(time.time()) + 60)
    assert not valid_web_auth_cookie(expired, secret)
    assert valid_web_auth_cookie(current, secret)
    assert not valid_web_auth_cookie(current[:-1] + "0", secret)


def test_secret_comparison_supports_non_ascii_passcodes():
    from umbrella.api.deps import secrets_equal

    assert secrets_equal("hōusehold-passcode", "hōusehold-passcode")
    assert not secrets_equal("hōusehold-passcode", "household-passcode")
