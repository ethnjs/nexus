"""add parent consent and age lock to users

Revision ID: d78afe03f6ef
Revises: 9a07e15a7b19
Create Date: 2026-12-14 12:01:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d78afe03f6ef"
down_revision: str | Sequence[str] | None = "9a07e15a7b19"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users", sa.Column("parent_consent_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("users", sa.Column("age_locked_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "age_locked_at")
    op.drop_column("users", "parent_consent_at")
