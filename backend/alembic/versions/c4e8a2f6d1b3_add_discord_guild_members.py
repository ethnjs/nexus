"""add discord guild members

Revision ID: c4e8a2f6d1b3
Revises: a9d3f1c7b2e4
Create Date: 2026-12-06 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4e8a2f6d1b3"
down_revision: str | Sequence[str] | None = "a9d3f1c7b2e4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "discord_guild_members",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("link_id", sa.Integer(), nullable=False),
        sa.Column("discord_user_id", sa.BigInteger(), nullable=False),
        sa.Column("verified", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(["link_id"], ["discord_guild_links.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("link_id", "discord_user_id", name="uq_discord_guild_member"),
    )
    op.create_index(
        op.f("ix_discord_guild_members_discord_user_id"),
        "discord_guild_members",
        ["discord_user_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_discord_guild_members_discord_user_id"), table_name="discord_guild_members"
    )
    op.drop_table("discord_guild_members")
