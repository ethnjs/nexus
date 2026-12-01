"""merge discord with form responses by membership

Revision ID: 46a684f0c92d
Revises: 62a3320628ce, b41fe6a01d1c
Create Date: 2026-12-01 02:06:32.944615

"""

from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "46a684f0c92d"
down_revision: str | Sequence[str] | None = ("62a3320628ce", "b41fe6a01d1c")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
