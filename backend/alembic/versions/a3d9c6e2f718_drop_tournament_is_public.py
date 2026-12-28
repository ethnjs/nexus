"""drop tournament is_public

Revision ID: a3d9c6e2f718
Revises: e7f3a9b2c541
Create Date: 2026-12-27

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a3d9c6e2f718"
down_revision: str | Sequence[str] | None = "e7f3a9b2c541"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_column("tournaments", "is_public")


def downgrade() -> None:
    op.add_column(
        "tournaments",
        sa.Column("is_public", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
