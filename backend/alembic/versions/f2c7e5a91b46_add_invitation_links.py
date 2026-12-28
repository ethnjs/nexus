"""add invitation links

Revision ID: f2c7e5a91b46
Revises: e1b6d4f82a35
Create Date: 2026-12-26

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f2c7e5a91b46"
down_revision: str | Sequence[str] | None = "e1b6d4f82a35"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("verification_tokens", sa.Column("tournament_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "verification_tokens_tournament_id_fkey",
        "verification_tokens",
        "tournaments",
        ["tournament_id"],
        ["id"],
        ondelete="CASCADE",
    )
    for table in ("email_codes", "sessions"):
        op.add_column(table, sa.Column("invitation_id", sa.Integer(), nullable=True))
        op.create_foreign_key(
            f"{table}_invitation_id_fkey",
            table,
            "verification_tokens",
            ["invitation_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    for table in ("sessions", "email_codes"):
        op.drop_constraint(f"{table}_invitation_id_fkey", table, type_="foreignkey")
        op.drop_column(table, "invitation_id")
    op.execute("DELETE FROM verification_tokens WHERE purpose = 'invitation'")
    op.drop_constraint(
        "verification_tokens_tournament_id_fkey", "verification_tokens", type_="foreignkey"
    )
    op.drop_column("verification_tokens", "tournament_id")
