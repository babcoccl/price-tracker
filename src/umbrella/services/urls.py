import ipaddress
from urllib.parse import urlparse


def validate_store_url(url: str) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Store URLs must use http or https")
    if parsed.username or parsed.password:
        raise ValueError("Store URLs must not contain credentials")
    return url.strip()


def hostname_matches(domain: str, hostname: str) -> bool:
    expected = domain.strip().lower().rstrip(".")
    candidate = hostname.strip().lower().rstrip(".")
    return candidate == expected or candidate.endswith(f".{expected}")


def validate_retailer_store_url(url: str, retailer_domain: str) -> str:
    cleaned = validate_store_url(url)
    try:
        parsed = urlparse(cleaned)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Store URL has an invalid port") from exc
    if port not in (None, 80, 443):
        raise ValueError("Store URLs must use standard http or https ports")
    hostname = parsed.hostname or ""
    try:
        if not ipaddress.ip_address(hostname).is_global:
            raise ValueError("Store URLs must use public destinations")
    except ValueError as exc:
        if "public destinations" in str(exc):
            raise
    if not hostname_matches(retailer_domain, hostname):
        raise ValueError("Store URL must belong to the selected retailer domain")
    return cleaned
