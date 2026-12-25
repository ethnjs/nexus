"""
Database initialization utilities.

Run directly to bring the schema up to date:
    python -m app.db.init_db

Or called automatically from app startup lifespan.
"""

import logging
from pathlib import Path

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import models  # noqa: F401 — must import so Base sees the models

settings = get_settings()
logger = logging.getLogger(__name__)

# backend/ — where alembic.ini and the alembic/ directory live.
BACKEND_ROOT = Path(__file__).resolve().parents[2]


def init_db() -> None:
    """Bring the database up to the migration head.

    This used to be Base.metadata.create_all(), which was a quiet source of
    drift: create_all builds any *missing* table straight from the models, so
    a migration's schema half would appear to have been applied while its data
    half never ran. That's how every tournament-owned form ended up without
    its tournament_forms companion row — the table existed, the backfill in
    8d55ec2b6640 never executed, and nothing errored. create_all also can't
    express an ALTER, so column-level changes never reached an existing dev
    database at all.

    Running the migrations instead makes alembic the single source of truth
    for schema in every environment. Note this is only wired up for
    development/preview (see app/main.py's lifespan) — production applies
    migrations as its own deploy step, not on boot.
    """
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    command.upgrade(cfg, "head")
    logger.info("Database migrated to head.")


def seed_dev_data(db: Session) -> None:
    """
    Seed dev database with:
    - 1 admin account  (role="admin")
    - 15 regular user accounts  (role="user")

    No tournament is created — tournament setup is handled separately.

    Idempotent per account — any email that already exists is skipped. A prod
    copy run through anonymize_users already holds user<id>@nexus.dev rows.
    """
    from app.core.auth import hash_password
    from app.core.user_emails import new_user
    from app.models.models import UserEmail

    # Admin account — full site-wide access, bypasses all tournament checks.
    # 15 regular user accounts — user1@nexus.dev .. user15@nexus.dev, all password "user1234"
    wanted = [("admin@nexus.dev", "admin1234", "Admin", "User", "admin")] + [
        (f"user{i}@nexus.dev", "user1234", "User", str(i), "user") for i in range(1, 16)
    ]
    existing = {
        email
        for (email,) in db.query(UserEmail.email).filter(
            UserEmail.email.in_([w[0] for w in wanted])
        )
    }
    missing = [w for w in wanted if w[0] not in existing]
    if not missing:
        logger.info("Dev seed already exists, skipping.")
        return

    db.add_all(
        new_user(
            email=email,
            hashed_password=hash_password(password),
            first_name=first_name,
            last_name=last_name,
            role=role,
            status="active",
        )
        for email, password, first_name, last_name, role in missing
    )
    db.commit()

    for email, password, *_, role in missing:
        logger.info("Seeded: %s / %s  (role=%s)", email, password, role)


if __name__ == "__main__":
    from app.db.session import SessionLocal

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    init_db()

    if settings.app_env in ("development", "preview"):
        with SessionLocal() as db:
            seed_dev_data(db)
