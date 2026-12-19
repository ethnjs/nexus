import os
from functools import lru_cache
from typing import Self

from pydantic import PositiveFloat, PositiveInt, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Production startup refuses this value. See main.py.
DEV_OAUTH_STATE_SECRET = "dev-oauth-state-secret-change-in-production"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "development"
    app_host: str = "0.0.0.0"
    app_port: int = 8000

    database_url: str = "postgresql://nexus:nexus@127.0.0.1:5432/nexus"

    # Echo every SQL statement. Off by default — the seed INSERTs alone bury
    # the request log at startup. Set SQL_ECHO=true in .env when debugging queries.
    sql_echo: bool = False

    google_service_account_file: str = "./credentials.json"
    google_service_account_json: str = ""  # JSON string — used in production instead of file

    api_key: str = ""  # The frontend proxy sends it as X-API-Key; RequestGate checks it.

    aws_access_key_id: str = ""
    aws_secret_access_key: str = ""
    aws_region: str = "us-west-2"
    email_from_address: str = "NEXUS <notifications@nexus.socalscioly.org>"
    # Blank sends no Reply-To, so replies go to the From address.
    email_reply_to: str = "support@nexus.socalscioly.org"
    ses_max_send_rate: PositiveFloat = 1.0
    ses_max_attempts: PositiveInt = 4
    ses_configuration_set: str = ""
    # /webhooks/ses/ accepts SNS messages only from this topic; blank rejects them all.
    ses_sns_topic_arn: str = ""

    frontend_url: str = "http://localhost:3000/"  # remember to set to actual url in prod

    # Web OAuth client for Google sign-in — not the service account above.
    google_oauth_client_id: str = ""
    google_oauth_client_secret: str = ""
    google_oauth_redirect_uri: str = ""
    # Signs the oauth_state cookie and build preview tokens. Production refuses the default.
    oauth_state_secret: str = DEV_OAUTH_STATE_SECRET

    discord_application_id: str = ""
    discord_public_key: str = ""
    discord_bot_token: str = ""
    discord_client_secret: str = ""
    # Dev only: registers slash commands on this one server instead of globally. Production
    # startup refuses it (main.py); never set it in preview either.
    discord_dev_guild_id: str = ""
    # Emergency switch for email outages: false skips sign-in and step-up codes.
    login_codes_required: bool = True

    @model_validator(mode="after")
    def require_email_in_production(self) -> Self:
        # Emails send in the background, and bounces arrive only through the configuration set
        # and topic, so a missing value would otherwise only show in logs.
        required = {
            "AWS_ACCESS_KEY_ID": self.aws_access_key_id,
            "AWS_SECRET_ACCESS_KEY": self.aws_secret_access_key,
            "SES_CONFIGURATION_SET": self.ses_configuration_set,
            "SES_SNS_TOPIC_ARN": self.ses_sns_topic_arn,
            "EMAIL_FROM_ADDRESS": self.email_from_address,
        }
        missing = [name for name, value in required.items() if not value]
        if self.app_env == "production" and missing:
            raise ValueError(f"{', '.join(missing)} must be set in production")
        return self


@lru_cache
def get_settings() -> Settings:
    """Cached settings instance — import and call this everywhere."""
    return Settings()


def discord_enabled() -> bool:
    """The Discord feature switch. Off under pytest, so tests opt in explicitly."""
    return bool(get_settings().discord_bot_token) and "PYTEST_CURRENT_TEST" not in os.environ
