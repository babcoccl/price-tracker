import httpx
import pytest

from umbrella.adapters.notifier import NoOpNotifier, NtfyNotifier, build_notifier
from umbrella.config import Settings


def settings_with_ntfy(url: str) -> Settings:
    return Settings(
        database_url="sqlite+aiosqlite:///:memory:",
        postgres_password="postgres-secret",
        umbrella_secret_key="api-secret",
        webhook_secret="webhook-secret",
        household_passcode="household-passcode",
        ntfy_url=url,
    )


def test_blank_and_placeholder_ntfy_urls_use_noop_notifier():
    assert isinstance(build_notifier(settings_with_ntfy("")), NoOpNotifier)
    assert isinstance(
        build_notifier(settings_with_ntfy("https://ntfy.sh/replace_with_private_topic")),
        NoOpNotifier,
    )


async def test_ntfy_notifier_sends_priority_tags_click_and_bearer_auth():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200)

    notifier = NtfyNotifier(
        "https://ntfy.test/private-topic",
        token="secret-token",
        transport=httpx.MockTransport(handler),
    )

    sent = await notifier.send(
        "Deal title",
        "Deal body",
        priority="high",
        tags=["shopping_cart", "money_with_wings"],
        click_url="https://umbrella.test/products/1",
    )

    assert sent is True
    request = requests[0]
    assert request.content == b"Deal body"
    assert request.headers["title"] == "Deal title"
    assert request.headers["priority"] == "high"
    assert request.headers["tags"] == "shopping_cart,money_with_wings"
    assert request.headers["click"] == "https://umbrella.test/products/1"
    assert request.headers["authorization"] == "Bearer secret-token"


async def test_ntfy_notifier_refuses_cleartext_bearer_token():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200)

    notifier = NtfyNotifier(
        "http://ntfy.test/private-topic",
        token="secret-token",
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(ValueError, match="HTTPS"):
        await notifier.send("Title", "Body")
    assert requests == []


async def test_ntfy_notifier_rfc2047_encodes_non_ascii_titles():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200)

    notifier = NtfyNotifier(
        "https://ntfy.test/private-topic", transport=httpx.MockTransport(handler)
    )

    assert await notifier.send("Café pods", "Body") is True
    assert requests[0].headers["title"] == "=?utf-8?q?Caf=C3=A9_pods?="
