from email.header import Header
from typing import Protocol

import httpx

from umbrella.config import Settings


class Notifier(Protocol):
    channel: str

    async def send(
        self,
        title: str,
        body: str,
        *,
        priority: str = "default",
        tags: list[str] | None = None,
        click_url: str | None = None,
    ) -> bool:
        """Deliver an alert; return True only when a real notification was accepted."""


def ascii_header_value(value: str) -> str:
    try:
        value.encode("ascii")
        return value
    except UnicodeEncodeError:
        return Header(value, "utf-8").encode()


class NoOpNotifier:
    channel = "noop"

    async def send(
        self,
        title: str,
        body: str,
        *,
        priority: str = "default",
        tags: list[str] | None = None,
        click_url: str | None = None,
    ) -> bool:
        return False


class NtfyNotifier:
    channel = "ntfy"

    def __init__(
        self, url: str, token: str = "", transport: httpx.BaseTransport | None = None
    ) -> None:
        self.url = url
        self.token = token
        self.transport = transport

    async def send(
        self,
        title: str,
        body: str,
        *,
        priority: str = "default",
        tags: list[str] | None = None,
        click_url: str | None = None,
    ) -> bool:
        if self.token and not self.url.lower().startswith("https://"):
            raise ValueError("NTFY_TOKEN requires an HTTPS NTFY_URL")
        headers = {
            "Title": ascii_header_value(title),
            "Priority": priority,
        }
        if tags:
            headers["Tags"] = ",".join(tags)
        if click_url:
            headers["Click"] = click_url
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        async with httpx.AsyncClient(timeout=10, transport=self.transport) as client:
            response = await client.post(self.url, content=body, headers=headers)
            response.raise_for_status()
        return True


def configured_ntfy_url(url: str) -> bool:
    normalized = url.strip().lower()
    return bool(
        normalized
        and "replace_with" not in normalized
        and "example" not in normalized
        and normalized.startswith(("http://", "https://"))
    )


def build_notifier(settings: Settings) -> Notifier:
    if configured_ntfy_url(settings.ntfy_url):
        return NtfyNotifier(settings.ntfy_url.strip(), settings.ntfy_token)
    return NoOpNotifier()
