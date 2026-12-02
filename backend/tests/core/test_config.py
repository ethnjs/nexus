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
    "email_from_address": "NEXUS <noreply@nexus.example>",
}

VALID_PRODUCTION: dict[str, Any] = {
    "app_env": "production",
    "api_key": "key",
    "oauth_state_secret": "a-real-secret",
    **_PRODUCTION_EMAIL,
}


def test_production_starts_with_every_required_setting():
    assert Settings(_env_file=None, **VALID_PRODUCTION).app_env == "production"


@pytest.mark.parametrize(
    ("override", "name"),
    [
        *(({name: ""}, name.upper()) for name in _PRODUCTION_EMAIL),
        ({"api_key": ""}, "API_KEY"),
        ({"oauth_state_secret": " "}, "OAUTH_STATE_SECRET"),
        ({"oauth_state_secret": DEV_OAUTH_STATE_SECRET}, "OAUTH_STATE_SECRET"),
        ({"discord_dev_guild_id": "123"}, "DISCORD_DEV_GUILD_ID"),
    ],
)
def test_production_refuses_each_bad_setting(override, name):
    with pytest.raises(ValidationError, match=name):
        Settings(_env_file=None, **{**VALID_PRODUCTION, **override})


def test_preview_needs_only_an_api_key():
    with pytest.raises(ValidationError, match="API_KEY must be set in preview"):
        Settings(_env_file=None, app_env="preview", api_key="")
    assert Settings(_env_file=None, app_env="preview", api_key="key", aws_access_key_id="").api_key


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
