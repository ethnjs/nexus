"""add discord help requests

Revision ID: caab728d65a2
Revises: 46a684f0c92d
Create Date: 2026-12-03 14:20:51.167264

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "caab728d65a2"
down_revision: str | Sequence[str] | None = "46a684f0c92d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "discord_help_requests",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("link_id", sa.Integer(), nullable=False),
        sa.Column("thread_id", sa.BigInteger(), nullable=False),
        sa.Column("requester_discord_id", sa.BigInteger(), nullable=False),
        sa.Column("tournament_event_id", sa.Integer(), nullable=True),
        sa.Column("urgency", sa.String(length=16), nullable=False),
        sa.Column("title", sa.String(length=100), nullable=False),
        sa.Column("details", sa.Text(), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["link_id"], ["discord_guild_links.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["tournament_event_id"], ["tournament_events.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("thread_id"),
    )
    op.create_index(
        op.f("ix_discord_help_requests_link_id"), "discord_help_requests", ["link_id"], unique=False
    )
    op.add_column("discord_guild_links", sa.Column("help_post_id", sa.BigInteger(), nullable=True))


def downgrade() -> None:
    op.drop_column("discord_guild_links", "help_post_id")
    op.drop_index(op.f("ix_discord_help_requests_link_id"), table_name="discord_help_requests")
    op.drop_table("discord_help_requests")
