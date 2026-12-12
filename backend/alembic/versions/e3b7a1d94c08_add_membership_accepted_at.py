"""membership accepted_at and age_consented_at

Every existing membership counts as accepted when it was created. age_consented_at replaces
age_disclosure and age_disclosure_at, which said the same thing twice.

Revision ID: e3b7a1d94c08
Revises: d7a4c2e9b1f6
Create Date: 2026-12-01 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e3b7a1d94c08"
down_revision: str | Sequence[str] | None = "d7a4c2e9b1f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tournament_memberships",
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "tournament_memberships",
        sa.Column("age_consented_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        sa.text(
            """
            UPDATE tournament_memberships
            SET accepted_at = created_at,
                age_consented_at = CASE
                    WHEN age_disclosure = 'consented' THEN COALESCE(age_disclosure_at, updated_at)
                END
            """
        )
    )
    op.drop_column("tournament_memberships", "age_disclosure_at")
    op.drop_column("tournament_memberships", "age_disclosure")


def downgrade() -> None:
    op.add_column(
        "tournament_memberships",
        sa.Column("age_disclosure", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "tournament_memberships",
        sa.Column("age_disclosure_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        sa.text(
            """
            UPDATE tournament_memberships
            SET age_disclosure = CASE WHEN age_consented_at IS NOT NULL THEN 'consented' END,
                age_disclosure_at = age_consented_at
            """
        )
    )
    op.drop_column("tournament_memberships", "age_consented_at")
    op.drop_column("tournament_memberships", "accepted_at")
