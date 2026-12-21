"""merge email suppressions with main

Revision ID: 57cfb33dd977
Revises: d5e1a8c3f940, d78afe03f6ef
Create Date: 2026-12-15 22:28:42.997339

"""

from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "57cfb33dd977"
down_revision: str | Sequence[str] | None = ("d5e1a8c3f940", "d78afe03f6ef")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
