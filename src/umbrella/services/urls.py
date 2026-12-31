from urllib.parse import urlparse


def validate_store_url(url: str) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Store URLs must use http or https")
    if parsed.username or parsed.password:
        raise ValueError("Store URLs must not contain credentials")
    return url.strip()
