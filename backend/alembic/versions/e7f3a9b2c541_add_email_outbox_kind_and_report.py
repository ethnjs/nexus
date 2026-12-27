"""add email_outbox kind and report

Revision ID: e7f3a9b2c541
Revises: d4b8f1c63a27
Create Date: 2026-12-27

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e7f3a9b2c541"
down_revision: str | Sequence[str] | None = "d4b8f1c63a27"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("email_outbox", sa.Column("kind", sa.String(length=32), nullable=True))
    op.add_column("email_outbox", sa.Column("report", sa.String(length=16), nullable=True))


def downgrade() -> None:
    op.drop_column("email_outbox", "report")
    op.drop_column("email_outbox", "kind")
