"""add verification_tokens.undo

Revision ID: b7e2c94d1a60
Revises: a4d81f6c2b97
Create Date: 2026-12-26

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b7e2c94d1a60"
down_revision: str | Sequence[str] | None = "a4d81f6c2b97"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("verification_tokens", sa.Column("undo", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("verification_tokens", "undo")
