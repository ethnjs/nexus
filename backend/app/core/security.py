import secrets

from fastapi import HTTPException, Security, status
from fastapi.security.api_key import APIKeyHeader

from app.core.config import get_settings

API_KEY_HEADER = APIKeyHeader(name="X-API-Key", auto_error=False)


def api_key_valid(api_key: str | None) -> bool:
    """Whether `api_key` matches API_KEY. Development and test with API_KEY unset accept any."""
    settings = get_settings()
    if settings.app_env in ("development", "test") and not settings.api_key:
        return True
    if not api_key or not settings.api_key:
        return False
    return secrets.compare_digest(api_key.encode(), settings.api_key.encode())


async def verify_api_key(api_key: str | None = Security(API_KEY_HEADER)) -> str | None:
    if not api_key_valid(api_key):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid or missing API key.",
        )
    return api_key
