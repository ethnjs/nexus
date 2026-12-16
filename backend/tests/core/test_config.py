"""Tests for app/core/config.py."""

from typing import Any

import pytest
from pydantic import ValidationError

from app.core.config import Settings

_PRODUCTION_EMAIL: dict[str, Any] = {
    "aws_access_key_id": "AKIA_TEST",
    "aws_secret_access_key": "secret",
    "ses_configuration_set": "nexus-events",
    "ses_sns_topic_arn": "arn:aws:sns:us-west-2:123:ses-events",
    "email_from_address": "NEXUS <noreply@nexus.example>",
}


@pytest.mark.parametrize("blank", list(_PRODUCTION_EMAIL))
def test_production_refuses_to_start_without_email_settings(blank):
    values: dict[str, Any] = {**_PRODUCTION_EMAIL, blank: ""}
    with pytest.raises(ValidationError, match=blank.upper()):
        Settings(_env_file=None, app_env="production", **values)


def test_production_starts_with_email_settings():
    settings = Settings(_env_file=None, app_env="production", **_PRODUCTION_EMAIL)
    assert settings.ses_sns_topic_arn


def test_development_starts_without_aws_keys():
    settings = Settings(
        _env_file=None, app_env="development", aws_access_key_id="", aws_secret_access_key=""
    )
    assert settings.aws_access_key_id == ""
