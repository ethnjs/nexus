import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.routing import APIRoute
from scalar_fastapi import get_scalar_api_reference
from starlette.middleware.sessions import SessionMiddleware

from app.api.routes import (
    admin_announcements,
    admin_emails,
    auth,
    events,
    form_imports,
    forms,
    invitations,
    join,
    oauth,
    season_event,
    security_log,
    universities,
    user_emails,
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
from app.api.routes.tournament import email_usage as tournament_email_usage
from app.api.routes.tournament import events as tournament_events
from app.api.routes.tournament import export_presets as tournament_export_presets
from app.api.routes.tournament import join_codes as tournament_join_codes
from app.api.routes.tournament import memberships as tournament_memberships
from app.api.routes.tournament import onboarding as tournament_onboarding
from app.api.routes.tournament import requests as tournament_requests
from app.api.routes.tournament import roles as tournament_roles
from app.api.routes.tournament import saved_filters as tournament_saved_filters
from app.api.routes.tournament import setup_checklist as tournament_setup_checklist
from app.api.routes.tournament import shifts as tournament_shifts
from app.api.routes.tournament import tracks as tournament_tracks
from app.api.routes.tournament import zones as tournament_zones
from app.core.config import get_settings
from app.core.log_handler import log_handler
from app.core.request_gate import RequestGate
from app.core.security import verify_api_key
from app.db.init_db import init_db, seed_dev_data

settings = get_settings()
DEV_DOCS = settings.app_env in ("development", "preview")


def _read_app_version() -> str:
    # backend/VERSION is written by the Release workflow; lives in backend/ so backend-only deploys ship it.
    version_file = Path(__file__).resolve().parents[1] / "VERSION"
    try:
        return version_file.read_text(encoding="utf-8").strip()
    except OSError:
        return "0.0.0-unknown"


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
    """uvicorn configures only its own loggers. This sends the rest through the same format: the
    app's, discord.py's, and alembic's migration steps at INFO, and every other library's warnings."""
    root = logging.getLogger()
    if log_handler not in root.handlers:
        root.addHandler(log_handler)
    for name in ("app", "discord", "alembic.runtime.migration"):
        logging.getLogger(name).setLevel(logging.INFO)
    # SQL_ECHO gives SQLAlchemy its own handler; without this, each statement would print twice.
    if get_settings().sql_echo:
        logging.getLogger("sqlalchemy.engine.Engine").propagate = False
    client = logging.getLogger("discord.client")
    if _quiet_reconnects not in client.filters:
        client.addFilter(_quiet_reconnects)


@asynccontextmanager
async def lifespan(app: FastAPI):
    import os

    testing = os.environ.get("PYTEST_CURRENT_TEST") is not None
    if not testing:
        _configure_logging()
    if not get_settings().login_codes_required:
        logging.getLogger(__name__).warning(
            "LOGIN_CODES_REQUIRED is false: sign-in and sensitive actions skip email codes"
        )

    leader = None
    if not testing:
        from app.core.discord.leader import start_leader
        from app.db.seed_canon_events import seed_events_and_categories
        from app.db.seed_universities import seed_universities
        from app.db.session import SessionLocal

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


# Paths RequestGate lets through without the API key: routes that check a caller's signature
# themselves, and the API reference.
PUBLIC_PATHS = {path for path in (app.openapi_url, app.docs_url) if path}
if app.docs_url and app.swagger_ui_oauth2_redirect_url:
    PUBLIC_PATHS.add(app.swagger_ui_oauth2_redirect_url)


def include_public_router(router: APIRouter) -> None:
    """Registers a router whose routes take no API key."""
    for route in router.routes:
        if not isinstance(route, APIRoute):
            raise RuntimeError(f"Public router has a {type(route).__name__}, not an APIRoute")
        # shortcut: exact-path match only; match routes when a public one needs path parameters.
        if "{" in route.path:
            raise RuntimeError(f"Public route {route.path} has a path parameter")
        PUBLIC_PATHS.add(route.path)
    app.include_router(router)


# RequestGate enforces the key; the dependency also lists it in /openapi.json.
api_key_dependency = Depends(verify_api_key)

app.include_router(auth.router, dependencies=[api_key_dependency])
app.include_router(oauth.router, dependencies=[api_key_dependency])
app.include_router(invitations.router, dependencies=[api_key_dependency])
app.include_router(join.router, dependencies=[api_key_dependency])
app.include_router(events.router, dependencies=[api_key_dependency])
app.include_router(events.admin_router, dependencies=[api_key_dependency])
app.include_router(season_event.router, dependencies=[api_key_dependency])
app.include_router(season_event.admin_router, dependencies=[api_key_dependency])
app.include_router(tournament_core.router, dependencies=[api_key_dependency])
app.include_router(tournament_events.router, dependencies=[api_key_dependency])
app.include_router(tournament_shifts.router, dependencies=[api_key_dependency])
app.include_router(tournament_memberships.router, dependencies=[api_key_dependency])
app.include_router(tournament_roles.router, dependencies=[api_key_dependency])
app.include_router(tournament_roles.membership_roles_router, dependencies=[api_key_dependency])
app.include_router(tournament_join_codes.router, dependencies=[api_key_dependency])
app.include_router(tournament_admin.router, dependencies=[api_key_dependency])
app.include_router(tournament_requests.router, dependencies=[api_key_dependency])
app.include_router(tournament_email_usage.router, dependencies=[api_key_dependency])
app.include_router(tournament_audit.router, dependencies=[api_key_dependency])
app.include_router(tournament_setup_checklist.router, dependencies=[api_key_dependency])
app.include_router(tournament_onboarding.router, dependencies=[api_key_dependency])
app.include_router(tournament_onboarding.member_router, dependencies=[api_key_dependency])
app.include_router(tournament_tracks.router, dependencies=[api_key_dependency])
app.include_router(tournament_buildings.router, dependencies=[api_key_dependency])
app.include_router(tournament_zones.router, dependencies=[api_key_dependency])
app.include_router(tournament_zones.assignments_router, dependencies=[api_key_dependency])
app.include_router(tournament_display_config.router, dependencies=[api_key_dependency])
app.include_router(tournament_assignments.router, dependencies=[api_key_dependency])
app.include_router(tournament_export_presets.router, dependencies=[api_key_dependency])
app.include_router(tournament_saved_filters.router, dependencies=[api_key_dependency])
app.include_router(users.router, dependencies=[api_key_dependency])
app.include_router(user_emails.router, dependencies=[api_key_dependency])
app.include_router(security_log.router, dependencies=[api_key_dependency])
app.include_router(admin_emails.router, dependencies=[api_key_dependency])
app.include_router(admin_announcements.router, dependencies=[api_key_dependency])
app.include_router(user_experience.router, dependencies=[api_key_dependency])
app.include_router(universities.router, dependencies=[api_key_dependency])
# Chapters aren't released, and the privacy policy doesn't cover them.
if settings.app_env != "production":
    app.include_router(chapter_core.router, dependencies=[api_key_dependency])
    app.include_router(chapter_admin.router, dependencies=[api_key_dependency])
    app.include_router(chapter_memberships.router, dependencies=[api_key_dependency])
    app.include_router(chapter_join_codes.router, dependencies=[api_key_dependency])
app.include_router(forms.router, dependencies=[api_key_dependency])
app.include_router(form_imports.router, dependencies=[api_key_dependency])
app.include_router(discord_guilds.router, dependencies=[api_key_dependency])
app.include_router(discord_admin.router, dependencies=[api_key_dependency])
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

# Added once every public path is known, and before CORS so CORS wraps it: preflights are
# answered without the key, and the gate's refusals still carry CORS headers.
app.add_middleware(RequestGate, public_paths=frozenset(PUBLIC_PATHS))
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
