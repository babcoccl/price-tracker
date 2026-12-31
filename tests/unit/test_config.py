import pytest
from pydantic import ValidationError

from umbrella.config import Settings


def valid_settings(**overrides):
    values = {
        "database_url": "sqlite+aiosqlite:///:memory:",
        "postgres_password": "secret-db-password",
        "umbrella_secret_key": "secret-api-key",
        "webhook_secret": "secret-webhook-key",
        "household_passcode": "secret-household-passcode",
    }
    values.update(overrides)
    return values


def test_settings_reject_example_secrets():
    with pytest.raises(ValidationError):
        Settings(**valid_settings(webhook_secret="change_me_webhook_shared_secret"))
    with pytest.raises(ValidationError):
        Settings(
            **valid_settings(
                database_url="postgresql+asyncpg://dealtracker:change_me_strong_password@db/umbrella"
            )
        )


def test_settings_reject_non_ascii_header_secrets():
    with pytest.raises(ValidationError):
        Settings(**valid_settings(umbrella_secret_key="secret-äpi-key"))
    with pytest.raises(ValidationError):
        Settings(**valid_settings(webhook_secret="secret-webhook-key-🔑"))


def test_settings_accept_operator_secrets():
    settings = Settings(**valid_settings())
    assert settings.webhook_secret == "secret-webhook-key"
    assert settings.household_passcode == "secret-household-passcode"


def test_household_passcode_is_optional_but_placeholder_is_rejected(monkeypatch):
    monkeypatch.delenv("HOUSEHOLD_PASSCODE", raising=False)
    values = valid_settings()
    del values["household_passcode"]
    settings = Settings(**values)
    assert settings.household_passcode == ""
    with pytest.raises(ValidationError):
        Settings(**valid_settings(household_passcode="change_me_household_passcode"))
