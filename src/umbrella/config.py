from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    postgres_user: str = "dealtracker"
    postgres_password: str
    postgres_db: str = "umbrella"

    umbrella_port: int = 8085
    umbrella_secret_key: str
    webhook_secret: str
    household_passcode: str = ""
    database_url: str
    sync_interval_hours: int = 6
    digest_cron_hour: int = 8
    tz: str = "America/New_York"

    pricebuddy_port: int = 8086
    pricebuddy_url: str = "http://pricebuddy:80"
    pricebuddy_api_key: str = "replace_after_first_boot"
    pricebuddy_app_key: str = "base64:replace_with_generated_laravel_key"

    llm_base_url: str = "http://192.168.1.50:8080/v1"
    llm_api_key: str = "local-no-key-required"
    llm_model: str = "default"
    llm_timeout_seconds: int = 45

    ntfy_url: str = "https://ntfy.sh/replace_with_private_topic"
    ntfy_token: str = ""

    imap_host: str = ""
    imap_port: int = 993
    imap_user: str = ""
    imap_password: str = ""
    imap_folder: str = "Promos"
    slickdeals_rss_urls: str = (
        "https://slickdeals.net/newsearch.php?mode=frontpage&searcharea=deals&searchin=first&rss=1"
    )
    searxng_url: str = "http://searxng:8080"

    @field_validator(
        "postgres_password", "umbrella_secret_key", "webhook_secret", "household_passcode"
    )
    @classmethod
    def reject_empty_or_example_secret(cls, value: str, info) -> str:
        placeholders = {
            "postgres_password": {"change_me_strong_password"},
            "umbrella_secret_key": {"change_me_random_hex_64"},
            "webhook_secret": {"change_me_webhook_shared_secret"},
            "household_passcode": {"change_me_household_passcode"},
        }
        if info.field_name == "household_passcode" and not value:
            return value
        if not value or value in placeholders[info.field_name]:
            raise ValueError(f"{info.field_name.upper()} must be set to a non-example secret")
        if info.field_name in {"umbrella_secret_key", "webhook_secret"}:
            try:
                value.encode("ascii")
            except UnicodeEncodeError as exc:
                raise ValueError(
                    f"{info.field_name.upper()} must contain only ASCII characters"
                ) from exc
        return value

    @field_validator("database_url")
    @classmethod
    def reject_example_database_url(cls, value: str) -> str:
        if not value or "change_me_strong_password" in value:
            raise ValueError("DATABASE_URL must be set and must not use the example password")
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
