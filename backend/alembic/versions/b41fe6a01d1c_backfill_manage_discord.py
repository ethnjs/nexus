"""backfill manage_discord onto existing director and coordinator roles

Revision ID: b41fe6a01d1c
Revises: da6a26648911
Create Date: 2026-11-29 00:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "b41fe6a01d1c"
down_revision: str | Sequence[str] | None = "da6a26648911"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The roles the default template gives it to, plus any role with Manage Tournament.
    op.execute(
        """
        UPDATE tournament_roles
        SET permissions = (permissions::jsonb || '["manage_discord"]'::jsonb)::json
        WHERE NOT permissions::jsonb ? 'manage_discord'
          AND (
            lower(label) IN ('tournament director', 'volunteer coordinator', 'test coordinator')
            OR permissions::jsonb ? 'manage_tournament'
          )
        """
    )


def downgrade() -> None:
    # Left in place: a role may have been given it by hand since.
    pass
