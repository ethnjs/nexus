import logging
import os
import sys
from functools import lru_cache
from typing import Literal, Self

from pydantic import PositiveFloat, PositiveInt, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.log_handler import log_handler

# Production refuses this value; see require_deployed_settings.
DEV_OAUTH_STATE_SECRET = "dev-oauth-state-secret-change-in-production"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: Literal["development", "preview", "production", "test"] = "development"
    app_host: str = "0.0.0.0"
    app_port: int = 8000

    database_url: str = "postgresql://nexus:nexus@127.0.0.1:5432/nexus"

    # Echo every SQL statement. Off by default — the seed INSERTs alone bury
    # the request log at startup. Set SQL_ECHO=true in .env when debugging queries.
    sql_echo: bool = False

    google_service_account_file: str = "./credentials.json"
    google_service_account_json: str = ""  # JSON string — used in production instead of file

    # The frontend proxy sends it as X-API-Key; RequestGate checks it, and development and test
    # skip the check while it's blank.
    api_key: str = ""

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

    frontend_url: str = "http://localhost:3000"

    # Signs the Google and Discord OAuth handshake cookie and lobot's build previews.
    oauth_state_secret: str = DEV_OAUTH_STATE_SECRET

    # Web OAuth client for Google sign-in — not the service account above.
    google_oauth_client_id: str = ""
    google_oauth_client_secret: str = ""

    discord_application_id: str = ""
    discord_public_key: str = ""
    discord_bot_token: str = ""
    discord_client_secret: str = ""
    # Dev only: registers slash commands on this one server instead of globally. Production
    # refuses it; never set it in preview either.
    discord_dev_guild_id: str = ""

    # Emergency switch for email outages: false skips sign-in and step-up codes.
    login_codes_required: bool = True

    @model_validator(mode="after")
    def require_deployed_settings(self) -> Self:
        problems = []
        # RequestGate refuses every request outside development and test while it's blank.
        if self.app_env in ("preview", "production") and not self.api_key:
            problems.append(f"API_KEY must be set in {self.app_env}")
        if self.app_env == "production":
            # Emails send in the background, and bounces arrive only through the configuration set
            # and topic, so a missing value would otherwise only show in logs.
            email = {
                "AWS_ACCESS_KEY_ID": self.aws_access_key_id,
                "AWS_SECRET_ACCESS_KEY": self.aws_secret_access_key,
                "SES_CONFIGURATION_SET": self.ses_configuration_set,
                "SES_SNS_TOPIC_ARN": self.ses_sns_topic_arn,
                "EMAIL_FROM_ADDRESS": self.email_from_address,
            }
            problems += [
                f"{name} must be set in production" for name, value in email.items() if not value
            ]
            if self.oauth_state_secret.strip() in ("", DEV_OAUTH_STATE_SECRET):
                problems.append("OAUTH_STATE_SECRET must be set in production")
            if self.discord_dev_guild_id:
                problems.append(
                    "DISCORD_DEV_GUILD_ID is for development only; unset it in production"
                )
        if problems:
            raise ValueError("\n".join(problems))
        return self


@lru_cache
def get_settings() -> Settings:
    """Cached settings instance — import and call this everywhere. Logs every problem and exits
    when the settings are invalid."""
    try:
        return Settings()
    except ValidationError as exc:
        # Settings load before the app configures logging, so attach the handler here.
        logger = logging.getLogger(__name__)
        if log_handler not in logger.handlers:
            logger.addHandler(log_handler)
        logger.propagate = False
        for error in exc.errors():
            # Never echo error["input"]: it can be a secret.
            name = "_".join(str(part) for part in error["loc"]).upper()
            for line in error["msg"].removeprefix("Value error, ").splitlines():
                logger.error(f"{name}: {line}" if name else line)
        sys.exit(1)


def discord_enabled() -> bool:
    """The Discord feature switch. Off under pytest, so tests opt in explicitly."""
    return bool(get_settings().discord_bot_token) and "PYTEST_CURRENT_TEST" not in os.environ
