import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.routing import APIRoute
from scalar_fastapi import get_scalar_api_reference
from starlette.middleware.sessions import SessionMiddleware
from uvicorn.logging import DefaultFormatter

from app.api.routes import (
    auth,
    events,
    form_imports,
    forms,
    join,
    oauth,
    season_event,
    universities,
    user_experience,
    users,
    webhooks,
)
from app.api.routes import chapter as chapter_core
from app.api.routes import tournament as tournament_core
from app.api.routes.chapter import admin as chapter_admin
from app.api.routes.chapter import join_codes as chapter_join_codes
from app.api.routes.chapter import memberships as chapter_memberships
from app.api.routes.discord import admin as discord_admin
from app.api.routes.discord import guilds as discord_guilds
from app.api.routes.discord import interactions as discord_interactions
from app.api.routes.tournament import admin as tournament_admin
from app.api.routes.tournament import assignments as tournament_assignments
from app.api.routes.tournament import audit as tournament_audit
from app.api.routes.tournament import buildings as tournament_buildings
from app.api.routes.tournament import display_config as tournament_display_config
from app.api.routes.tournament import events as tournament_events
from app.api.routes.tournament import export_presets as tournament_export_presets
from app.api.routes.tournament import join_codes as tournament_join_codes
from app.api.routes.tournament import memberships as tournament_memberships
from app.api.routes.tournament import onboarding as tournament_onboarding
from app.api.routes.tournament import roles as tournament_roles
from app.api.routes.tournament import saved_filters as tournament_saved_filters
from app.api.routes.tournament import setup_checklist as tournament_setup_checklist
from app.api.routes.tournament import shifts as tournament_shifts
from app.api.routes.tournament import tracks as tournament_tracks
from app.api.routes.tournament import zones as tournament_zones
from app.core.config import DEV_OAUTH_STATE_SECRET, get_settings
from app.core.request_gate import RequestGate
from app.core.security import verify_api_key
from app.db.init_db import init_db, seed_dev_data

settings = get_settings()
DEV_DOCS = settings.app_env in ("development", "preview")

if settings.app_env == "production" and settings.oauth_state_secret == DEV_OAUTH_STATE_SECRET:
    raise RuntimeError("OAUTH_STATE_SECRET must be set in production")
if settings.app_env == "production" and settings.discord_dev_guild_id:
    raise RuntimeError("DISCORD_DEV_GUILD_ID is for development only; unset it in production")


def _read_app_version() -> str:
    # backend/VERSION is written by the Release workflow; lives in backend/ so backend-only deploys ship it.
    version_file = Path(__file__).resolve().parents[1] / "VERSION"
    try:
        return version_file.read_text(encoding="utf-8").strip()
    except OSError:
        return "0.0.0-unknown"


_log_handler = logging.StreamHandler()
_log_handler.setFormatter(DefaultFormatter("%(levelprefix)s [%(name)s] %(message)s"))

# What discord.py's Client.connect logs, with the traceback, before retrying a dropped gateway.
DISCORD_RECONNECT = "Attempting a reconnect in %.2fs"


class QuietReconnects(logging.Filter):
    """Turns discord.py's gateway reconnect log into one WARNING line: it retries on its own, and
    the traceback is only ever network internals."""

    def filter(self, record: logging.LogRecord) -> bool:
        exc = record.exc_info[1] if record.exc_info else None
        if record.msg == DISCORD_RECONNECT and exc is not None:
            reason = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            record.msg = "Lost the Discord gateway connection (%s); reconnecting in %.2fs"
            record.args = (reason, *(record.args or ()))
            record.exc_info = None
            record.exc_text = None
            record.levelno = logging.WARNING
            record.levelname = "WARNING"
        return True


_quiet_reconnects = QuietReconnects()


def _configure_logging() -> None:
    """uvicorn configures only its own loggers; this surfaces the app's and discord.py's."""
    for name in ("app", "discord"):
        logger = logging.getLogger(name)
        logger.setLevel(logging.INFO)
        if _log_handler not in logger.handlers:
            logger.addHandler(_log_handler)
        logger.propagate = False
    client = logging.getLogger("discord.client")
    if _quiet_reconnects not in client.filters:
        client.addFilter(_quiet_reconnects)


@asynccontextmanager
async def lifespan(app: FastAPI):
    import os

    if not get_settings().login_codes_required:
        logging.getLogger(__name__).warning(
            "LOGIN_CODES_REQUIRED is false: sign-in and sensitive actions skip email codes"
        )

    leader = None
    if os.environ.get("PYTEST_CURRENT_TEST") is None:
        from app.core.discord.leader import start_leader
        from app.db.seed_canon_events import seed_events_and_categories
        from app.db.seed_universities import seed_universities
        from app.db.session import SessionLocal

        _configure_logging()
        is_dev = get_settings().app_env in ("development", "preview")
        # Production migrates in the Procfile before uvicorn starts.
        if is_dev:
            init_db()

        with SessionLocal() as db:
            seed_events_and_categories(db)
            seed_universities(db)
            if is_dev:
                seed_dev_data(db)

        # The leader runs APScheduler and the Discord gateway; see core/discord/leader.py.
        leader = start_leader()

    yield

    if leader is not None:
        await leader.stop()
        from app.services.discord.rest import close_rest

        await close_rest()


app = FastAPI(
    title="NEXUS",
    description="Backend API for NEXUS — Science Olympiad tournament management",
    version=_read_app_version(),
    lifespan=lifespan,
    redirect_slashes=False,
    # Docs UIs are dev-only; in prod the docs site renders the reference from /openapi.json.
    docs_url="/docs" if DEV_DOCS else None,
    redoc_url=None,
)

# oauth_state cookie: the signed Google and Discord OAuth handshakes, not login.
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.oauth_state_secret,
    session_cookie="oauth_state",
    max_age=600,
    same_site="lax",
    https_only=settings.app_env in ("production", "preview"),
    path="/",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://nexus.socalscioly.org",
        "https://docs.ethanshih.com",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Paths RequestGate lets through without the API key: routes that check a caller's signature
# themselves, and the API reference.
PUBLIC_PATHS = {path for path in (app.openapi_url, app.docs_url) if path}
if app.docs_url and app.swagger_ui_oauth2_redirect_url:
    PUBLIC_PATHS.add(app.swagger_ui_oauth2_redirect_url)


def include_public_router(router: APIRouter) -> None:
    """Registers a router whose routes take no API key."""
    for route in router.routes:
        assert isinstance(route, APIRoute)
        # shortcut: exact-path match only; match routes when a public one needs path parameters.
        if "{" in route.path:
            raise RuntimeError(f"Public route {route.path} has a path parameter")
        PUBLIC_PATHS.add(route.path)
    app.include_router(router)


# RequestGate enforces the key; the dependency also lists it in /openapi.json.
api_key_dependency = Depends(verify_api_key)

app.include_router(auth.router, prefix="", dependencies=[api_key_dependency])
app.include_router(oauth.router, prefix="", dependencies=[api_key_dependency])
app.include_router(join.router, prefix="", dependencies=[api_key_dependency])
app.include_router(events.router, prefix="", dependencies=[api_key_dependency])
app.include_router(events.admin_router, prefix="", dependencies=[api_key_dependency])
app.include_router(season_event.router, prefix="", dependencies=[api_key_dependency])
app.include_router(season_event.admin_router, prefix="", dependencies=[api_key_dependency])
app.include_router(tournament_core.router, prefix="", dependencies=[api_key_dependency])
app.include_router(tournament_events.router, prefix="", dependencies=[api_key_dependency])
app.include_router(tournament_shifts.router, prefix="", dependencies=[api_key_dependency])
app.include_router(tournament_memberships.router, prefix="", dependencies=[api_key_dependency])
app.include_router(tournament_roles.router, prefix="", dependencies=[api_key_dependency])
app.include_router(
    tournament_roles.membership_roles_router, prefix="", dependencies=[api_key_dependency]
)
app.include_router(tournament_join_codes.router, prefix="", dependencies=[api_key_dependency])
app.include_router(tournament_admin.router, prefix="", dependencies=[api_key_dependency])
app.include_router(tournament_audit.router, prefix="", dependencies=[api_key_dependency])
app.include_router(tournament_setup_checklist.router, prefix="", dependencies=[api_key_dependency])
app.include_router(tournament_onboarding.router, prefix="", dependencies=[api_key_dependency])
app.include_router(
    tournament_onboarding.member_router, prefix="", dependencies=[api_key_dependency]
)
app.include_router(tournament_tracks.router, prefix="", dependencies=[api_key_dependency])
app.include_router(tournament_buildings.router, prefix="", dependencies=[api_key_dependency])
app.include_router(tournament_zones.router, prefix="", dependencies=[api_key_dependency])
app.include_router(
    tournament_zones.assignments_router, prefix="", dependencies=[api_key_dependency]
)
app.include_router(tournament_display_config.router, prefix="", dependencies=[api_key_dependency])
app.include_router(tournament_assignments.router, prefix="", dependencies=[api_key_dependency])
app.include_router(tournament_export_presets.router, prefix="", dependencies=[api_key_dependency])
app.include_router(tournament_saved_filters.router, prefix="", dependencies=[api_key_dependency])
app.include_router(users.router, prefix="", dependencies=[api_key_dependency])
app.include_router(user_experience.router, prefix="", dependencies=[api_key_dependency])
app.include_router(universities.router, prefix="", dependencies=[api_key_dependency])
# Chapters aren't released, and the privacy policy doesn't cover them.
if settings.app_env != "production":
    app.include_router(chapter_core.router, prefix="", dependencies=[api_key_dependency])
    app.include_router(chapter_admin.router, prefix="", dependencies=[api_key_dependency])
    app.include_router(chapter_memberships.router, prefix="", dependencies=[api_key_dependency])
    app.include_router(chapter_join_codes.router, prefix="", dependencies=[api_key_dependency])
app.include_router(forms.router, prefix="", dependencies=[api_key_dependency])
app.include_router(forms.admin_router, prefix="", dependencies=[api_key_dependency])
app.include_router(form_imports.router, prefix="", dependencies=[api_key_dependency])
app.include_router(discord_guilds.router, prefix="", dependencies=[api_key_dependency])
app.include_router(discord_admin.router, prefix="", dependencies=[api_key_dependency])
include_public_router(discord_interactions.router)
include_public_router(webhooks.router)


@app.get("/health", tags=["meta"])
def health_check():
    return {"status": "ok", "env": settings.app_env}


PUBLIC_PATHS.add("/health")


if DEV_DOCS:

    @app.get("/reference", include_in_schema=False)
    async def scalar_reference():
        return get_scalar_api_reference(
            openapi_url="/openapi.json",
            title="NEXUS API Reference",
        )

    PUBLIC_PATHS.add("/reference")

# Added last so it runs first, before CORS and before any route reads the body, and once
# every public path is known.
app.add_middleware(RequestGate, public_paths=frozenset(PUBLIC_PATHS))
