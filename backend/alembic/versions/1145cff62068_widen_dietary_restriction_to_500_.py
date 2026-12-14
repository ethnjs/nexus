"""widen dietary_restriction to 500 characters

Revision ID: 1145cff62068
Revises: c4e8a2f6d1b3
Create Date: 2026-12-13 21:44:20.583902

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "1145cff62068"
down_revision: str | Sequence[str] | None = "c4e8a2f6d1b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("users", "membership_people")


def upgrade() -> None:
    for table in TABLES:
        op.alter_column(
            table,
            "dietary_restriction",
            existing_type=sa.VARCHAR(length=255),
            type_=sa.String(length=500),
            existing_nullable=True,
        )


def downgrade() -> None:
    for table in TABLES:
        # Cuts values over 255 characters, which would otherwise fail the narrowing.
        op.alter_column(
            table,
            "dietary_restriction",
            existing_type=sa.String(length=500),
            type_=sa.VARCHAR(length=255),
            existing_nullable=True,
            postgresql_using="left(dietary_restriction, 255)",
        )
