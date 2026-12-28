"""add declined_at to tournament memberships

Revision ID: 5e7c1b9d3a42
Revises: 7d2b94e1c0fa
Create Date: 2026-12-24

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5e7c1b9d3a42"
down_revision: str | Sequence[str] | None = "7d2b94e1c0fa"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tournament_memberships",
        sa.Column("declined_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        "ck_membership_declined_guest",
        "tournament_memberships",
        "is_guest OR declined_at IS NULL",
    )


def downgrade() -> None:
    op.drop_constraint("ck_membership_declined_guest", "tournament_memberships", type_="check")
    op.drop_column("tournament_memberships", "declined_at")
