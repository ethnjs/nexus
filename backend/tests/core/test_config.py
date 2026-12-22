"""Tests for app/core/config.py."""

import io
import logging
from typing import Any

import pytest
from pydantic import ValidationError

from app.core.config import DEV_OAUTH_STATE_SECRET, Settings, get_settings
from app.core.log_handler import log_handler

_PRODUCTION_EMAIL: dict[str, Any] = {
    "aws_access_key_id": "AKIA_TEST",
    "aws_secret_access_key": "secret",
    "ses_configuration_set": "nexus-events",
    "ses_sns_topic_arn": "arn:aws:sns:us-west-2:123:ses-events",
}

# Optional, but all or nothing in preview and production.
_FEATURE_GROUPS: dict[str, Any] = {
    "google_oauth_client_id": "id",
    "google_oauth_client_secret": "secret",
    "discord_application_id": "123",
    "discord_public_key": "key",
    "discord_client_secret": "secret",
}

VALID_PRODUCTION: dict[str, Any] = {
    "app_env": "production",
    "api_key": "key",
    "oauth_state_secret": "a-real-secret",
    "frontend_url": "https://nexus.example",
    "database_url": "postgresql://nexus:secret@db.internal:5432/nexus",
    "discord_bot_token": "token",
    **_PRODUCTION_EMAIL,
    **_FEATURE_GROUPS,
}


def test_production_starts_with_every_required_setting():
    assert Settings(_env_file=None, **VALID_PRODUCTION).app_env == "production"


@pytest.mark.parametrize(
    ("override", "name"),
    [
        *(({name: ""}, name.upper()) for name in (*_PRODUCTION_EMAIL, *_FEATURE_GROUPS)),
        ({"api_key": ""}, "API_KEY"),
        ({"frontend_url": "http://localhost:3000"}, "FRONTEND_URL"),
        ({"database_url": "postgresql://nexus:nexus@127.0.0.1:5432/nexus"}, "DATABASE_URL"),
        ({"oauth_state_secret": " "}, "OAUTH_STATE_SECRET"),
        ({"oauth_state_secret": DEV_OAUTH_STATE_SECRET}, "OAUTH_STATE_SECRET"),
        ({"discord_dev_guild_id": "123"}, "DISCORD_DEV_GUILD_ID"),
    ],
)
def test_production_refuses_each_bad_setting(override, name):
    with pytest.raises(ValidationError, match=name):
        Settings(_env_file=None, **{**VALID_PRODUCTION, **override})


def test_preview_needs_an_api_key_and_whole_feature_groups():
    with pytest.raises(ValidationError, match="API_KEY must be set in preview"):
        Settings(_env_file=None, app_env="preview", api_key="")
    with pytest.raises(ValidationError, match="GOOGLE_OAUTH_CLIENT_SECRET must be set in preview"):
        Settings(_env_file=None, app_env="preview", api_key="key", google_oauth_client_id="id")
    assert Settings(_env_file=None, app_env="preview", api_key="key", aws_access_key_id="").api_key


@pytest.mark.parametrize("url", ["nexus.example", "ftp://nexus.example", "https://"])
def test_frontend_url_must_be_an_http_url(url):
    with pytest.raises(ValidationError, match="frontend_url"):
        Settings(_env_file=None, frontend_url=url)


def test_blank_variable_takes_the_default(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "")
    monkeypatch.setenv("SES_MAX_SEND_RATE", "")
    settings = Settings(_env_file=None)
    assert (settings.aws_region, settings.ses_max_send_rate) == ("us-west-2", 1.0)


def test_development_starts_without_production_settings():
    settings = Settings(
        _env_file=None,
        app_env="development",
        api_key="",
        aws_access_key_id="",
        aws_secret_access_key="",
    )
    assert settings.oauth_state_secret == DEV_OAUTH_STATE_SECRET


def _exit_log(monkeypatch, env: dict[str, str]) -> str:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    stream = io.StringIO()
    monkeypatch.setattr(log_handler, "stream", stream)
    # get_settings() attaches the handler and stops propagation; undo both after the test.
    logger = logging.getLogger("app.core.config")
    monkeypatch.setattr(logger, "handlers", [])
    monkeypatch.setattr(logger, "propagate", True)
    with pytest.raises(SystemExit) as exit_info:
        get_settings.__wrapped__()
    assert exit_info.value.code == 1
    return stream.getvalue()


def test_invalid_production_settings_exit_listing_every_problem(monkeypatch):
    log = _exit_log(
        monkeypatch,
        {
            "APP_ENV": "production",
            "AWS_ACCESS_KEY_ID": "",
            "API_KEY": "",
            "OAUTH_STATE_SECRET": "",
            "DISCORD_DEV_GUILD_ID": "secret-guild-id",
        },
    )
    for name in ("AWS_ACCESS_KEY_ID", "API_KEY", "OAUTH_STATE_SECRET", "DISCORD_DEV_GUILD_ID"):
        assert f"ERROR:    [app.core.config] {name} " in log
    assert "secret-guild-id" not in log


@pytest.mark.parametrize("app_env", ["prod", "Production"])
def test_unknown_app_env_is_refused(app_env):
    with pytest.raises(ValidationError, match="APP_ENV|app_env"):
        Settings(_env_file=None, app_env=app_env)


def test_malformed_setting_exits_naming_it_without_its_value(monkeypatch):
    log = _exit_log(monkeypatch, {"APP_PORT": "not-a-port"})
    assert "ERROR:    [app.core.config] APP_PORT: " in log
    assert "not-a-port" not in log
